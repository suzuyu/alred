import React, { useEffect, useRef, useState } from "react";
import { Dialog } from "./IpamControls";
import { DeviceLog } from "./DeviceLog";
import { Access, Fact, Space, memberLabel, stamp } from "./ipamModel";

type Link = NonNullable<Fact["attachments"]>[number];
type Capture = {
  content: string;
  output_start_line?: number;
  command: string;
  record?: string;
  at: string;
};

function LogText({
  content,
  start = 1,
  f,
  link,
}: {
  content: string;
  start?: number;
  f: Fact;
  link?: Link;
}) {
  const mark = useRef<HTMLElement>(null);
  useEffect(() => {
    mark.current?.scrollIntoView({ block: "center" });
  }, [content]);
  const lines = content.split("\n");
  // Match whole addresses only. If the same IP recurs in different VRFs
  // never guess the right occurrence from the order of the lines.
  const compact = (s: string) => s.toLowerCase().replace(/[.:-]/g, "");
  const address = new RegExp(
    "(^|[^0-9a-f:.])" + f.ip.replaceAll(".", "\\.") + "(?![0-9a-f:.])",
    "i",
  );
  // MAC rows are command-relative. ARP and ND rows refer to the input file.
  const line = link?.line ?? (f.line ? f.line - start + 1 : undefined);
  let hit = -1;
  for (let i = 0; i < lines.length; i++) {
    if (line !== undefined && i + 1 !== line) continue;
    const row = lines[i];
    if (link) {
      if (
        !f.mac ||
        !compact(row).includes(compact(f.mac)) ||
        !row.includes(link.port)
      )
        continue;
    } else {
      if (!address.test(row)) continue;
      if (
        f.kind === "evpn" &&
        (!f.mac || !compact(row).includes(compact(f.mac)))
      )
        continue;
      if (
        f.kind === "route" &&
        !row.includes(f.ip + (f.ip.includes(":") ? "/128" : "/32"))
      )
        continue;
    }
    if (hit !== -1) {
      hit = -1;
      break;
    }
    hit = i;
  }
  const hop =
    f.kind === "evpn" &&
    !link &&
    f.paths?.some(
      (p) =>
        p.next_hop && lines[hit + 1]?.trim().split(/\s+/)[0] === p.next_hop,
    );
  const end = hit + (hop ? 2 : 1);
  return (
    <>
      <small>
        {hit >= 0
          ? "強調表示　出力 " + (hit + 1) + " 行目"
          : "該当行を特定できないため、強調表示を省略しています。"}
      </small>
      <pre className="ip-output" tabIndex={0}>
        {hit < 0 ? (
          content
        ) : (
          <>
            {hit > 0 && lines.slice(0, hit).join("\n") + "\n"}
            <mark ref={mark}>{lines.slice(hit, end).join("\n")}</mark>
            {"\n" + lines.slice(end).join("\n")}
          </>
        )}
      </pre>
    </>
  );
}

type Origin = { a: Access; f: Fact; job: string; link?: Link };
function CaptureDialog({
  a,
  f,
  job,
  link,
  close,
}: Origin & { close: () => void }) {
  const [data, set] = useState<Capture>(),
    [error, fail] = useState(""),
    [full, expand] = useState(false);
  const { host, source } = link ?? f;
  const config = !!f.record && !link;
  const path = config
    ? "projects/" +
      encodeURIComponent(a.project) +
      "/devices/" +
      encodeURIComponent(host) +
      "/config?" +
      new URLSearchParams({
        scope_id: a.scope,
        record_id: f.record!,
        mode: "sanitized",
        comparison: "collection",
      })
    : a.base +
      "/evidence?" +
      new URLSearchParams({
        scope_id: a.scope,
        job,
        generation: a.view.generation,
        space: f.space!,
        ip: f.ip,
        host,
        source,
      });
  useEffect(() => {
    let active = true;
    a.request(path)
      .then((v) => {
        if (!active) return;
        if (config) {
          if (
            v.record_id !== f.record ||
            v.hostname !== host ||
            v.mode !== "sanitized"
          )
            throw Error("Config の記録を照合できません。");
          set({
            command: "保存 Config",
            at: v.collected_at,
            content: v.content,
          });
        } else set(v);
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [path]);
  return (
    <Dialog title={config ? "保存 Config" : "収集ログ"} close={close}>
      <p>
        {host} ／ {f.ip} ／ マスク表示
      </p>
      {error ? (
        <p role="alert">{error}</p>
      ) : !data ? (
        <p role="status">記録を確認中…</p>
      ) : (
        <>
          <div className="ip-row">
            <b>{data.command}</b> {stamp(data.at)} JST
            {data.record && (
              <button onClick={() => expand(!full)}>
                {full ? "該当コマンドに戻る" : "機器一覧の収集ログを開く"}
              </button>
            )}
          </div>
          {full && data.record ? (
            <DeviceLog
              project={a.project}
              hostname={host}
              scope={a.scope}
              generation={a.view.generation}
              initialRecord={data.record}
              get={a.request}
            />
          ) : (
            <LogText
              start={data.output_start_line}
              content={data.content}
              f={f}
              link={link}
            />
          )}
        </>
      )}
    </Dialog>
  );
}

export function LogButton(props: Origin) {
  const [open, set] = useState(false);
  return (
    <>
      <button className="ip-log-button" onClick={() => set(true)}>
        ログ詳細
      </button>
      {open && <CaptureDialog {...props} close={() => set(false)} />}
    </>
  );
}

export function Connections({ facts, s }: { facts: Fact[]; s: Space }) {
  const groups = new Map<string, Fact[]>();
  for (const f of facts) {
    if (!f.mac) continue;
    const key = JSON.stringify([f.fabric, f.vrf, f.mac]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(f);
  }
  if (!groups.size) return <p>MAC アドレス・学習ポート未確認</p>;
  const values = (items: string[]) =>
    [...new Set(items)].join("、") || "未確認";
  return (
    <section>
      <h4>接続先と MAC アドレス</h4>
      {[...groups].map(([key, rows]) => {
        const first = rows[0],
          member = s.members.find(
            (m) => m.fabric === first.fabric && m.vrf === first.vrf,
          );
        const links = rows.flatMap((f) => f.attachments ?? []);
        const paths = rows.flatMap((f) => f.paths ?? []);
        const sources = values(
          rows.map((f) =>
            f.kind === "evpn" ? "EVPN Type 2" : f.kind.toUpperCase(),
          ),
        );
        return (
          <table
            key={key}
            className="ip-connections"
            aria-label="接続先と MAC アドレス"
          >
            <tbody>
              <tr>
                <th scope="row">MAC アドレス</th>
                <td>
                  <strong>{first.mac}</strong>　{sources}
                </td>
              </tr>
              <tr>
                <th scope="row">
                  MAC 学習先
                  <br />
                  （接続先候補）
                </th>
                <td>
                  {values(
                    links.map(
                      (l) =>
                        l.host +
                        " " +
                        l.port +
                        " ／ VLAN " +
                        l.vlan +
                        (l.vpc ? " ／ vPC " + l.vpc : ""),
                    ),
                  )}
                </td>
              </tr>
              <tr>
                <th scope="row">EVPN 広告元</th>
                <td>
                  {values(
                    rows
                      .filter((f) => f.paths?.some((p) => p.local))
                      .map((f) => f.host),
                  )}
                </td>
              </tr>
              <tr>
                <th scope="row">VTEP 候補</th>
                <td>
                  {values(
                    paths
                      .filter((p) => p.next_hop)
                      .map(
                        (p) =>
                          "Next Hop " +
                          p.next_hop +
                          " ／ " +
                          (p.candidates.join("、") || "機器未確認"),
                      ),
                  )}
                </td>
              </tr>
              <tr>
                <th scope="row">Fabric ／ VRF</th>
                <td>
                  {member ? memberLabel(member) : first.fabric} ／ {first.vrf}
                </td>
              </tr>
              <tr>
                <th scope="row">ネットワーク</th>
                <td>
                  {values(
                    rows.flatMap((f) =>
                      f.l2vni
                        ? ["L2VNI " + f.l2vni]
                        : f.interface
                          ? [f.interface]
                          : [],
                    ),
                  )}{" "}
                  ／ L3VNI {member?.vni ?? "未確認"}
                </td>
              </tr>
            </tbody>
          </table>
        );
      })}
      <small>学習先や EVPN 広告から端末の直結は確定できません。</small>
    </section>
  );
}
