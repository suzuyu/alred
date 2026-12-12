import React from "react";
import { DetailTable, LogicalStateTable } from "./TopologyOperationalTables";
import { collectedAtLabel, topologyTime } from "./topologyTime";

import { logicalVlans } from "./logicalGraph";
export function LogicalDetails({
  host,
  data,
  vrf = "",
}: {
  host: string;
  data: any;
  vrf?: string;
}) {
  const item = data.logical_catalog?.[host];
  if (!item)
    return (
      <p>
        論理構成の詳細は未生成です。同じ保存データから構成図を再生成してください。
      </p>
    );
  const stamp =
    item.collected_at ||
    (data.selection?.entries || []).find(
      (e: any) =>
        e.hostname === host && ["config", "running_config"].includes(e.kind),
    )?.collected_at;
  const interfaces = item.interfaces.filter((i: any) => !vrf || i.vrf === vrf);
  return (
    <section aria-label={`${host} の論理構成情報`}>
      <p>
        表示ソースデータ：生成時に固定した {item.source} / parser{" "}
        {item.parser_version} / {collectedAtLabel}：{topologyTime(stamp)}
      </p>
      <DetailTable
        label="VRF と IP 設定"
        columns={["Interface", "VRF（機器内）", "IPv4 CIDR", "IPv6 CIDR"]}
        rows={interfaces.map((i: any) => [
          i.interface,
          i.vrf,
          i.ipv4.join(", "),
          i.ipv6.join(", "),
        ])}
      />
      {[...new Set<string>(interfaces.map((i: any) => i.vrf))].map((v) => (
        <section key={v}>
          <h4>VRF：{v}</h4>
          <LogicalStateTable
            data={data}
            ends={interfaces
              .filter((i: any) => i.vrf === v)
              .map((i: any) => host + ":" + i.interface)}
            vrf={v}
          />
        </section>
      ))}
      <DetailTable
        label="VLAN・Port-channel 設定"
        columns={[
          "Interface",
          "Mode",
          "Access VLAN",
          "Native VLAN",
          "許可 VLAN（Config の定義内）",
          "Port-channel",
          "LACP 設定",
          "解析",
        ]}
        rows={item.ports.map((p: any) => [
          p.interface,
          p.mode,
          p.access_vlan,
          p.native_vlan,
          logicalVlans(p)?.join(", "),
          p.port_channel,
          p.lacp_mode,
          p.status,
        ])}
      />
      <p>
        trunk の許可 VLAN は稼働 VLAN を保証しません。STP forwarding・LACP
        の稼働状態は未取得です。SVI／subinterface を含む表示です。同名 VRF
        や同一サブネットだけでは結線を確定しません。
      </p>
    </section>
  );
}
export function LogicalLink({ edge, data }: { edge: any; data: any }) {
  const ends = ["source", "target"].map((side) => ({
    host: edge.data[side + "_host"],
    port: edge.data[side + "_interface"],
  }));
  const ports = ends.map((e) =>
    data.logical_catalog?.[e.host]?.ports.find(
      (p: any) => p.interface === e.port,
    ),
  );
  const vlans = ports.map(logicalVlans);
  return (
    <section aria-label="論理結線の設定">
      <DetailTable
        label="論理結線の端点"
        columns={[
          "機器",
          "Interface",
          "VRF",
          "CIDR",
          "Mode",
          "許可 VLAN",
          "Native VLAN",
          "Port-channel",
        ]}
        rows={ends.map((e, i) => {
          const ip = data.logical_catalog?.[e.host]?.interfaces.find(
            (p: any) => p.interface === e.port,
          );
          return [
            e.host,
            e.port,
            ip?.vrf,
            ip ? [...ip.ipv4, ...ip.ipv6].join(", ") : null,
            ports[i]?.mode,
            vlans[i]?.join(", "),
            ports[i]?.native_vlan,
            ports[i]?.port_channel,
          ];
        })}
      />
      {vlans.every((v) => v !== null && v !== undefined) && (
        <p>
          両端の共通 VLAN：
          {vlans[0]!.filter((v) => vlans[1]!.includes(v)).join(", ") || "なし"}
        </p>
      )}
      {ports.every((p) => p?.mode === "trunk") &&
        ports[0].native_vlan !== ports[1].native_vlan && (
          <p>native VLAN 不一致：両端の設定を確認してください。</p>
        )}
      {ends.map((e) => {
        const ip = data.logical_catalog?.[e.host]?.interfaces.find(
          (p: any) => p.interface === e.port,
        );
        return ip ? (
          <section key={e.host + e.port}>
            <h4>
              {e.host} / VRF {ip.vrf}
            </h4>
            <LogicalStateTable
              data={data}
              ends={[e.host + ":" + e.port]}
              vrf={ip.vrf}
            />
          </section>
        ) : null;
      })}
      <p>
        結線証跡上の設定を表示しています。疎通・STP forwarding・LACP
        成立の保証ではありません。
      </p>
    </section>
  );
}
