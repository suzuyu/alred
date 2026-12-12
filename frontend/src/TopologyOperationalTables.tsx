import { collectedAtLabel, topologyTime } from "./topologyTime";
import React from "react";
export const portName = (v: string) =>
  v.replace(/^Eth(?:ernet)?(?=\d)/i, "Ethernet");
export function DetailTable({
  label,
  columns,
  rows,
}: {
  label: string;
  columns: string[];
  rows: any[][];
}) {
  return (
    <div className="account-table-scroll">
      <table className="account-table" aria-label={label}>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j}>
                  {v == null || v === ""
                    ? "未取得"
                    : columns[j] === collectedAtLabel
                      ? topologyTime(v)
                      : String(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {!rows.length && <p>{label}：未取得・解析結果なし</p>}
    </div>
  );
}
export function OspfTable({
  data,
  hosts,
  ends,
}: {
  data: any;
  hosts: string[];
  ends?: string[];
}) {
  const rows = hosts.flatMap((h) =>
    (data.operational?.[h]?.ospf || [])
      .filter(
        (o: any) =>
          !ends || ends.some((e) => e === `${h}:${portName(o.interface)}`),
      )
      .map((o: any) => [
        h,
        o.process,
        o.interface,
        o.neighbor_id,
        o.address,
        o.state,
        o.uptime,
        data.operational[h].sources?.ospf_neighbors?.collected_at,
      ]),
  );
  return (
    <>
      <h3>OSPF（default VRF）</h3>
      <DetailTable
        label="OSPF 隣接状態"
        columns={[
          "観測機器",
          "Process",
          "Interface",
          "Neighbor ID",
          "Neighbor IP",
          "State",
          "Up time",
          collectedAtLabel,
        ]}
        rows={rows}
      />
    </>
  );
}
export function BgpTable({ sessions }: { sessions: any[] }) {
  const rows = sessions.flatMap((s) => {
    const observations = s.observations.filter((o: any) => !o.configured);
    return observations.length
      ? observations.map((o: any) => [
          o.observer,
          o.peer_address,
          o.remote_as,
          o.state,
          o.prefixes_received,
          s.relationship,
          o.observed_at,
        ])
      : [
          [
            s.endpoints.map((e: any) => e.node).join(" ↔ "),
            s.endpoints.map((e: any) => e.address || "未解決").join(" ↔ "),
            null,
            "未取得（設定情報のみ）",
            null,
            s.relationship,
            null,
          ],
        ];
  });
  return (
    <DetailTable
      label="BGP 観測状態"
      columns={[
        "観測機器",
        "Peer IP",
        "Remote AS",
        "State",
        "受信 prefix",
        "関係",
        collectedAtLabel,
      ]}
      rows={rows}
    />
  );
}
export function LogicalStateTable({
  data,
  ends,
  vrf = "default",
}: {
  data: any;
  ends: string[];
  vrf?: string;
}) {
  const rows = ends.map((e) => {
    const [h, ...parts] = e.split(":");
    const i = portName(parts.join(":"));
    const value = Object.entries(
      (vrf === "default"
        ? data.operational?.[h]?.interfaces
        : data.operational?.[h]?.vrf_interfaces?.[vrf]) || {},
    ).find(([key]) => portName(key) === i)?.[1] as any;
    return [
      h,
      i,
      value?.address,
      value?.protocol,
      value?.link,
      value?.admin,
      data.operational?.[h]?.sources?.ip_interface_brief_all?.collected_at,
      value
        ? "保存済み観測"
        : missingReason(
            data.operational?.[h]?.sources?.ip_interface_brief_all,
          ).replaceAll("default VRF", `VRF ${vrf}`),
    ];
  });
  return (
    <DetailTable
      label="論理 interface 状態"
      columns={[
        "機器",
        "Interface",
        "IP",
        "Protocol",
        "Link",
        "Admin",
        collectedAtLabel,
        "取得状況・対処",
      ]}
      rows={rows}
    />
  );
}

function missingReason(source: any) {
  if (!source)
    return "この生成結果に状態情報がありません。保存済みログを確認して図を再生成してください。";
  if (source.status === "missing")
    return "生成元に show ip interface brief vrf all がありません。network-baseline-nxos で再収集して図を再生成してください（show interface brief は別コマンド）。";
  if (source.status === "collection_failed")
    return "コマンド収集に失敗しました。保存ログを確認して再収集してください。";
  if (source.status === "unrecognized")
    return "ログはありますが default VRF の状態を解析できません。表示ソースのコマンド出力を確認してください。";
  return "default VRF の出力に該当 interface がありません。VRF・interface 名と保存ログを確認してください。";
}
