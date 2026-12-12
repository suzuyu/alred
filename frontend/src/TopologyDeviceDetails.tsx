import { LogicalDetails } from "./LogicalTopology";
import {
  OspfTable,
  BgpTable,
  LogicalStateTable,
} from "./TopologyOperationalTables";
import React, { useState } from "react";
import { Tabs, Tab, TabTitleText } from "@patternfly/react-core";

export function TopologyDeviceDetails({
  host,
  initialView,
  detail,
  data = {},
  children,
}: {
  host: string;
  initialView: string;
  detail?: any;
  data?: any;
  children: React.ReactNode;
}) {
  const [tab, setTab] = useState(
    initialView === "underlay" || initialView.startsWith("logical-")
      ? "logical"
      : initialView === "evpn"
        ? "evpn"
        : "physical",
  );
  return (
    <section aria-label={`${host} の機器詳細`}>
      <h2>{host} の機器詳細</h2>
      <Tabs
        activeKey={tab}
        onSelect={(_, key) => setTab(String(key))}
        aria-label="機器詳細の表示切替"
      >
        <Tab eventKey="physical" title={<TabTitleText>物理</TabTitleText>}>
          <h3>{host} の接続先</h3>
          {children}
        </Tab>
        <Tab
          eventKey="logical"
          title={<TabTitleText>論理（VRF／VLAN）</TabTitleText>}
        >
          <LogicalDetails host={host} data={data} />
          <h3>default VRF</h3>
          <p>
            保存 Config の IP
            設定です。以下の状態は保存した収集時点の値です。到達性を保証しません。
          </p>
          {!detail ? (
            <p>
              この生成結果には機器詳細がありません。構成図を再生成してください。
            </p>
          ) : (
            <>
              <p>
                表示ソースデータ：{detail.source} / parser{" "}
                {detail.parser_version}
              </p>
              <div className="account-table-scroll">
                <table
                  className="account-table"
                  aria-label="default VRF の IP 情報"
                >
                  <thead>
                    <tr>
                      <th>インターフェース</th>
                      <th>IPv4（CIDR）</th>
                      <th>IPv6（CIDR）</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.interfaces.map((item: any) => (
                      <tr key={item.interface}>
                        <th>{item.interface}</th>
                        <td>{item.ipv4.join(", ") || "記録なし"}</td>
                        <td>{item.ipv6.join(", ") || "記録なし"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!detail.interfaces.length && (
                <p>
                  default VRF の IP
                  設定を解析できませんでした。未設定とは断定できません。
                </p>
              )}
            </>
          )}
          <LogicalStateTable
            data={data}
            ends={(detail?.interfaces || []).map(
              (i: any) => `${host}:${i.interface}`,
            )}
          />
          <OspfTable data={data} hosts={[host]} />
        </Tab>
        <Tab eventKey="evpn" title={<TabTitleText>EVPN／BGP</TabTitleText>}>
          <p>BGP 設定と保存した収集時点の観測状態です。</p>
          {!detail ? (
            <p>
              この生成結果には機器詳細がありません。構成図を再生成してください。
            </p>
          ) : (
            <>
              <p>
                表示ソースデータ：{detail.source} / parser{" "}
                {detail.parser_version}
              </p>
              {detail.bgp.map((process: any) => (
                <section key={process.local_as}>
                  <h3>Local AS：{process.local_as}</h3>
                  <p>
                    Router ID：{process.router_id || "記録なし"} / Cluster ID：
                    {process.cluster_id || "記録なし"}
                  </p>
                  <div className="account-table-scroll">
                    <table
                      className="account-table"
                      aria-label={`AS ${process.local_as} の EVPN neighbor`}
                    >
                      <thead>
                        <tr>
                          <th>Neighbor</th>
                          <th>Remote AS</th>
                          <th>Update source</th>
                          <th>EVPN AF</th>
                          <th>RR client</th>
                          <th>設定解析</th>
                        </tr>
                      </thead>
                      <tbody>
                        {process.neighbors.map((n: any) => (
                          <tr key={n.address}>
                            <th>{n.address}</th>
                            <td>{n.remote_as || "未解決"}</td>
                            <td>{n.update_source || "記録なし"}</td>
                            <td>{n.evpn ? "あり" : "未確認"}</td>
                            <td>{n.rr_client ? "あり" : "記録なし"}</td>
                            <td>{n.resolution}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              ))}
              {!detail.bgp.length && (
                <p>
                  EVPN BGP
                  設定の解析結果がありません。未設定とは断定できません。
                </p>
              )}
            </>
          )}
          <BgpTable
            sessions={(data.bgp_sessions || []).filter((s: any) =>
              s.endpoints.some((e: any) => e.node === host),
            )}
          />
        </Tab>
      </Tabs>
    </section>
  );
}
