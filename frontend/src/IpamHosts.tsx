import React, { useEffect, useState } from "react";
import { Dialog, useExport } from "./IpamControls";
import { Usage } from "./IpamBlocks";
import {
  Access,
  Fact,
  Space,
  Host,
  Segment,
  labels,
  stamp,
  pageHosts,
  memberLabel,
  within,
} from "./ipamModel";

import { Connections, LogButton } from "./IpamEvidence";

function Evidence({ fact: f, a, job }: { fact: Fact; a: Access; job: string }) {
  return (
    <article>
      <LogButton a={a} f={f} job={job} />
      <b>{f.source}</b>　{stamp(f.at)} JST
      <br />
      観測機器 {f.host}　{f.interface}　{f.mac}　{f.protocol}
      {f.kind === "evpn" && (
        <>
          <p>
            EVPN Type 2　L2VNI {f.l2vni ?? "未確認"}　VRF {f.vrf}
          </p>
          {f.paths?.length ? (
            f.paths.map((path, i) => (
              <p key={i}>
                {path.local
                  ? "ローカル広告 " + f.host
                  : path.local === false
                    ? "リモート広告"
                    : "広告元未確認"}
                {" ／ Next Hop "}
                {path.next_hop || "未確認"}
                <br />
                VTEP 候補（同一 Fabric）{" "}
                {path.candidates.join("、") || "未確認"}
              </p>
            ))
          ) : (
            <p>広告元未確認（経路情報なし）</p>
          )}
          <small>
            物理的な接続先・ポートは EVPN 広告だけでは確定できません。
          </small>
        </>
      )}
      {f.attachments?.length ? (
        <section className="ip-learning">
          <strong>接続先候補（MAC 学習） {f.attachment_count} 件</strong>
          {f.attachments.map((link, i) => (
            <div key={i}>
              <b>
                {link.host}　{link.port}
              </b>
              {" ／ VLAN "}
              {link.vlan}
              {link.vpc && "　vPC " + link.vpc}
              {link.members.length > 0 && (
                <div>稼働メンバー　{link.members.join("、")}</div>
              )}
              {link.neighbors.map((n, j) => (
                <div key={j}>
                  LLDP　{n.port} → {n.host}　{n.remote_port}
                </div>
              ))}
              <LogButton a={a} f={f} job={job} link={link} />
              <small>
                {link.source}　{stamp(link.at)} JST　出力 {link.line} 行目
              </small>
            </div>
          ))}
          {(f.attachment_count ?? 0) > f.attachments.length && (
            <small>先頭 {f.attachments.length} 件を表示</small>
          )}
          <small>
            学習ポートの先に別の機器がある場合があります。端末の直結は未確認です。
          </small>
        </section>
      ) : f.mac ? (
        <small>　学習ポート未確認</small>
      ) : null}
      {"origin" in f && (
        <p>
          経路リーク　{f.origin || "取込元未確認"} → {f.vrf}（参考のみ）
        </p>
      )}
      {f.record && <small>Config 記録 ID {f.record}</small>}
    </article>
  );
}
function HostLocation({ host }: { host: Host }) {
  const ports = new Set<string>();
  const macs = new Set<string>(),
    devices = new Set<string>();
  for (const f of host.evidence) {
    if (f.mac) macs.add(f.mac);
    for (const link of f.attachments ?? [])
      ports.add(link.host + " " + link.port);
    for (const path of f.paths ?? []) {
      if (path.local) devices.add(f.host);
      path.candidates.forEach((name) => devices.add(name));
    }
  }
  const summary = (values: Set<string>) =>
    [...values][0] +
    (values.size > 1 ? " ほか " + (values.size - 1) + " 件" : "");
  return (
    <>
      {ports.size > 0 && (
        <small className="ip-mac">学習 {summary(ports)}</small>
      )}
      {macs.size > 0 && <small className="ip-mac">MAC {summary(macs)}</small>}
      {devices.size > 0 && (
        <small className="ip-location">広告元候補 {summary(devices)}</small>
      )}
    </>
  );
}
function History({ a, s, t }: { a: Access; s: Space; t: Segment }) {
  const gens = a.view.generations.filter(
    (g) => g.at && s.members.some((m) => g.fabrics.includes(m.fabric)),
  );
  const [before, setBefore] = useState(gens.at(-2)?.id || ""),
    [after, setAfter] = useState(gens.at(-1)?.id || ""),
    [common, setCommon] = useState(true);
  const [diff, setDiff] = useState<{
      before: number;
      after: number;
      devices: number;
      coverage_changed: boolean;
      added: string[];
      missing: string[];
      mac: string[];
      port: string[];
    }>(),
    [error, setError] = useState(""),
    [pending, setPending] = useState(false);
  const latest =
    gens.at(-1) === a.view.generations.at(-1) ? gens.at(-1) : undefined;
  async function compare() {
    setDiff(undefined);
    setError("");
    setPending(true);
    try {
      setDiff(
        await a.request(
          a.base +
            "/compare?" +
            new URLSearchParams({
              scope_id: a.scope,
              generation: a.view.generation,
              space: s.key,
              cidr: t.cidr,
              before,
              after,
              common: String(common),
            }),
        ),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  const quality =
    latest?.quality.filter((q) =>
      s.members.some((m) => m.fabric === q.fabric),
    ) || [];
  const rate = (n: number) =>
    n + " IP（" + ((100 * n) / Number(t.stats.target)).toFixed(2) + "%）";
  const alerts = t.hosts.filter((h) => h.alerts.length);
  const imports = t.hosts.flatMap((h) =>
    h.evidence.filter((f) => "origin" in f),
  );
  return (
    <details className="ip-ops">
      <summary>運用確認</summary>
      <p>
        固定した表示世代 {a.view.generation.slice(0, 12)} ／
        予約・除外は台帳を参照。外部の固定割当・DHCP は未確認です。
      </p>
      {[...a.view.notices, ...a.view.coverage.issues.map((i) => i.message)].map(
        (n, i) => (
          <p key={i}>{n}</p>
        ),
      )}
      <h4>収集品質</h4>
      {latest ? (
        <>
          <p>
            収集完了 {stamp(latest.at)} JST　成功ソースあり{" "}
            {
              new Set(
                quality.filter((q) => q.status === "成功").map((q) => q.device),
              ).size
            }{" "}
            / {new Set(quality.map((q) => q.device)).size} 台
          </p>
          <div className="ip-scroll">
            <table>
              <thead>
                <tr>
                  <th>機器・出典</th>
                  <th>結果</th>
                  <th>記録</th>
                  <th>取得 JST</th>
                  <th>鮮度</th>
                </tr>
              </thead>
              <tbody>
                {quality.map((q, i) => (
                  <tr key={i}>
                    <td>
                      <details>
                        <summary>
                          {q.host} ／ {q.source}
                        </summary>
                        {latest.id} · parser {q.parser || "未確認"} · {q.sha256}
                      </details>
                    </td>
                    <td>{q.status}</td>
                    <td>
                      {q.count} 件 ／ 対応不明 {q.unresolved}
                    </td>
                    <td>{stamp(q.at)}</td>
                    <td>{q.freshness}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p>対象の Health 収集は未確認です。</p>
      )}
      <h4>利用記録率の推移・変化</h4>
      {gens.length < 2 ? (
        <p>比較には参照できる 2 世代が必要です。</p>
      ) : (
        <fieldset disabled={pending}>
          <div className="ip-row">
            {[false, true].map((side) => (
              <label key={String(side)}>
                {side ? "比較先" : "基準"}
                <select
                  value={side ? after : before}
                  onChange={(e) => {
                    setDiff(undefined);
                    (side ? setAfter : setBefore)(e.target.value);
                  }}
                >
                  {gens.map((g) => (
                    <option key={g.id} value={g.id}>
                      {stamp(g.at)} · {g.id.slice(0, 8)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <label>
              比較対象
              <select
                aria-label="比較対象"
                value={common ? "common" : "all"}
                onChange={(e) => {
                  setDiff(undefined);
                  setCommon(e.target.value === "common");
                }}
              >
                <option value="common">共通成功機器のみ</option>
                <option value="all">全収集結果</option>
              </select>
            </label>
            <button onClick={compare}>世代を比較</button>
          </div>
          {error && <p role="alert">{error}</p>}
          {diff && (
            <>
              <b>
                {rate(diff.before)} → {rate(diff.after)}
              </b>
              <p>
                共通成功 {diff.devices} 台　
                {diff.coverage_changed ? "取得範囲の差あり" : "取得範囲一致"}
              </p>
              {(
                [
                  ["added", "新規観測"],
                  ["missing", "未再観測"],
                  ["mac", "MAC 変更"],
                  ["port", "IF 変更"],
                ] as const
              ).map(([key, label]) => (
                <p key={key}>
                  {label} {diff[key].length} 件　{diff[key].join("、")}
                </p>
              ))}
            </>
          )}
        </fieldset>
      )}
      <h4>重複・移動の確認（{alerts.length}）</h4>
      {alerts.map((h) => (
        <p key={h.ip}>
          {h.ip}　{h.alerts.join(" ／ ")}
        </p>
      ))}
      <h4>経路リーク（{imports.length}）</h4>
      {imports.map((f, i) => (
        <p key={i}>
          {f.ip}　{f.origin || "取込元未確認"} → {f.vrf} ／ {f.source}
        </p>
      ))}
    </details>
  );
}

export type Position = { page: number; query: string; full: boolean };
export const initial: Position = { page: 0, query: "", full: false };
export function Hosts({
  a,
  s,
  t,
  job,
  pos,
  change,
  width,
  setWidth,
  pin,
  setPin,
  back,
}: {
  a: Access;
  s: Space;
  t: Segment;
  job: ReturnType<typeof useExport>;
  pos: Position;
  change: (v: Position) => void;
  width: number;
  setWidth: (v: number) => void;
  pin: boolean;
  setPin: (v: boolean) => void;
  back: () => void;
}) {
  const [current, setCurrent] = useState<Host>();
  const { page, query, full } = pos;
  const { rows, pages, range, total } = pageHosts(t, full, query, page);
  const boundary = t.hosts.filter((h) => h.edge);
  const filtered = (format: string) =>
    job.download({
      space: s.key,
      format,
      mask: true,
      full,
      cidr: t.cidr,
      query,
    });
  return (
    <section className="ip-panel" aria-label="セグメント詳細">
      <div className="ip-row">
        <button className="ip-link" onClick={back}>
          ‹ セグメント一覧
        </button>
        <h3>{t.cidr}</h3>
        <span className="ip-tag">実セグメント</span>
      </div>
      <Usage s={t} />
      <details>
        <summary>配置・Gateway・割当根拠</summary>
        {t.placements.map((p, i) => (
          <p key={i}>
            {memberLabel(s.members.find((m) => m.fabric === p.fabric)!)} ／{" "}
            {p.origin} ／ {p.gateway} {p.interface}　VLAN {p.vlan ?? "—"}　L2VNI{" "}
            {p.vni ?? "—"}
          </p>
        ))}
        {s.ranges
          .filter((r) => within(r.cidr, t.cidr) || within(t.cidr, r.cidr))
          .map((r, i) => (
            <p key={i}>
              {r.kind} {r.cidr} {r.state}
            </p>
          ))}
      </details>
      {a.view.generations.at(-1)?.at &&
        a.view.generations
          .at(-1)
          ?.quality.some((q) =>
            s.members.some((m) => m.fabric === q.fabric),
          ) && (
          <small>
            最新収集 {stamp(a.view.generations.at(-1)?.at)} JST ／
            欠損と鮮度は運用確認を参照
          </small>
        )}
      <History a={a} s={s} t={t} />
      <div className="ip-row">
        <h3>ホスト IP</h3>
        <span>
          {total} 件 {range}{" "}
          {!full && !!t.edges.length && "（境界 2 行を除く）"}
        </span>
        <div className="ip-switch">
          <button
            aria-pressed={!full}
            onClick={() => change({ ...pos, page: 0, full: false })}
          >
            記録のみ
          </button>
          {t.af === 4 && (
            <button
              aria-pressed={full}
              onClick={() => change({ ...pos, page: 0, full: true })}
            >
              全アドレス
            </button>
          )}
        </div>
      </div>
      {boundary.map((h) => (
        <button key={h.ip} className="ip-warning" onClick={() => setCurrent(h)}>
          境界に記録あり　{h.ip}
        </button>
      ))}
      <div className="ip-row">
        <input
          type="search"
          aria-label="セグメント内の IP"
          placeholder={full ? "表示区画内の IP" : "セグメント内の IP"}
          title="部分一致。先頭に = を指定すると完全一致"
          value={query}
          maxLength={128}
          onChange={(e) =>
            change({ ...pos, query: e.target.value, page: full ? page : 0 })
          }
        />
        {pages > 1 && (
          <>
            <button
              disabled={!page}
              onClick={() => change({ ...pos, page: page - 1 })}
            >
              前へ
            </button>
            <label>
              {full ? "/24 区画" : "ページ"}{" "}
              <input
                type="number"
                min="1"
                max={pages}
                value={page + 1}
                onChange={(e) =>
                  change({
                    ...pos,
                    page: Math.max(
                      0,
                      Math.min(
                        pages - 1,
                        Math.floor(Number(e.target.value)) - 1,
                      ),
                    ),
                  })
                }
              />{" "}
              / {pages}
            </label>
            <button
              disabled={page >= pages - 1}
              onClick={() => change({ ...pos, page: page + 1 })}
            >
              次へ
            </button>
          </>
        )}
        <details>
          <summary>列設定</summary>
          <label>
            IP 列幅
            <input
              type="range"
              min="140"
              max="390"
              value={width}
              onChange={(e) => setWidth(Number(e.target.value))}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={pin}
              onChange={() => setPin(!pin)}
            />{" "}
            IP 列を固定
          </label>
        </details>
      </div>
      <div className="ip-scroll ip-hosts" tabIndex={0}>
        <table className={pin ? "ip-pin" : ""}>
          <thead>
            <tr>
              <th style={{ minWidth: width }}>IP アドレス</th>
              <th>状態</th>
              <th>根拠・機器</th>
              <th>最終取得 JST</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((h) => {
              const last = h.evidence
                .slice()
                .sort((x, y) => Date.parse(y.at) - Date.parse(x.at))[0];
              return (
                <tr
                  key={h.ip}
                  data-host-ip={h.edge && !full ? undefined : h.ip}
                  data-boundary={h.edge || undefined}
                >
                  <td>
                    <button className="ip-link" onClick={() => setCurrent(h)}>
                      {h.ip}
                    </button>
                    <HostLocation host={h} />
                  </td>
                  <td>
                    <span data-kind={h.status}>
                      {h.edge ? h.edge + "アドレス" : labels[h.status]}
                    </span>
                    {h.edge && <small> 集計対象外</small>}
                    {!!h.alerts.length && " ※"}
                  </td>
                  <td data-evidence={last ? true : undefined}>
                    {last
                      ? last.source +
                        " · " +
                        last.host +
                        (h.evidence.length > 1
                          ? " ＋" + (h.evidence.length - 1)
                          : "")
                      : "—"}
                  </td>
                  <td data-evidence={last ? true : undefined}>
                    {last ? stamp(last.at) : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!total && <p>この条件の IP 記録はありません。</p>}
      <div className="ip-row">
        <button disabled={job.busy} onClick={() => filtered("csv")}>
          絞り込んだ一覧を CSV 取得
        </button>
        <button disabled={job.busy} onClick={() => filtered("md")}>
          Markdown 取得
        </button>
        <small>
          全ページ・機器マスクあり{!full && !!t.edges.length && "・境界を除く"}
        </small>
      </div>
      {current && (
        <Dialog
          title={current.ip + " の詳細"}
          close={() => setCurrent(undefined)}
        >
          <p>
            {current.edge || labels[current.status]} ／ {s.name} ／ {t.cidr}
          </p>
          {current.alerts.map((msg) => (
            <p className="ip-warning" key={msg}>
              {msg}
            </p>
          ))}
          {current.evidence.length > 0 && (
            <>
              <Connections facts={current.evidence} s={s} />
              <h4>観測の根拠</h4>
              {[
                ["MAC 学習・ARP・ND", "arp", "nd", "incomplete"],
                ["EVPN Type 2", "evpn"],
                ["経路・BGP・ルートリーク", "route"],
                ["Config", "config"],
              ].map(([title, ...kinds]) => {
                const rows = current.evidence.filter((f) =>
                  kinds.includes(f.kind),
                );
                return (
                  rows.length > 0 && (
                    <details key={title}>
                      <summary>
                        {title}（{rows.length} 件）
                      </summary>
                      {rows.map((f, i) => (
                        <Evidence
                          a={a}
                          key={i}
                          fact={f}
                          job={a.view.generations.at(-1)?.id || ""}
                        />
                      ))}
                    </details>
                  )
                );
              })}
            </>
          )}
          {a.view.generations.some(
            (g) => g.at && s.members.some((m) => g.fabrics.includes(m.fabric)),
          ) && (
            <AddressHistory
              key={a.view.generation + current.ip}
              a={a}
              space={s.key}
              ip={current.ip}
            />
          )}
        </Dialog>
      )}
    </section>
  );
}

type SavedFact = Fact & { job: string };

function AddressHistory({
  a,
  space,
  ip,
}: {
  a: Access;
  space: string;
  ip: string;
}) {
  const [open, show] = useState(false);
  const [attempt, retry] = useState(0);
  const [rows, setRows] = useState<SavedFact[]>();
  const [error, setError] = useState("");
  const generation = a.view.generation;
  const path =
    a.base +
    "/history?" +
    new URLSearchParams({ generation, scope_id: a.scope, space, ip });
  useEffect(() => {
    if (!open) return;
    let active = true;
    a.request(path)
      .then((result) => {
        if (!active) return;
        if (result.generation !== generation)
          throw Error("表示世代が変わりました。割当情報を再取得してください。");
        setRows(
          result.facts.sort(
            (x: SavedFact, y: SavedFact) => Date.parse(x.at) - Date.parse(y.at),
          ),
        );
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [path, open, attempt]);
  return (
    <details
      onToggle={(event) => {
        if (event.target !== event.currentTarget) return;
        show(event.currentTarget.open);
        if (!event.currentTarget.open) {
          setRows(undefined);
          setError("");
        }
      }}
    >
      <summary>
        保存済み Health 履歴{rows && "（" + rows.length + " 件）"}
      </summary>
      {open &&
        (error ? (
          <p role="alert">
            {error}{" "}
            <button
              onClick={() => {
                setError("");
                retry(attempt + 1);
              }}
            >
              履歴を再取得
            </button>
          </p>
        ) : !rows ? (
          <p role="status">この IP の履歴を確認中…</p>
        ) : !rows.length ? (
          <p>この IP の参照可能な履歴はありません。</p>
        ) : (
          <>
            <p>
              初回 {stamp(rows[0].at)} ／ 最終 {stamp(rows.at(-1)?.at)} JST
            </p>
            {rows.map((f, i) => (
              <details key={i}>
                <summary>
                  {stamp(f.at)} · {f.host} · {f.source}
                </summary>
                {f.job}
                <Evidence a={a} fact={f} job={f.job} />
              </details>
            ))}
          </>
        ))}
    </details>
  );
}
