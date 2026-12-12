import { LogicalLink } from "./LogicalTopology";
import { collectedAtLabel } from "./topologyTime";
import {
  DetailTable,
  OspfTable,
  BgpTable,
  LogicalStateTable,
} from "./TopologyOperationalTables";
import React, { useState } from "react";
import { Button, Tabs, Tab, TabTitleText } from "@patternfly/react-core";
import { Connections } from "./ConnectionsTable";

const port = (v: string) => v.replace(/^Eth(?:ernet)?(?=\d)/i, "Ethernet");
const endpoint = (v: any) => (v ? `${v.node}:${port(v.interface || "")}` : "");
const normalized = (v: string) => {
  const i = v.indexOf(":");
  if (i < 0) return v + ":";
  return v.slice(0, i) + ":" + port(v.slice(i + 1));
};
export function TopologyLinkDetails({
  edge,
  view = "physical",
  data,
  restricted,
  onClose,
}: {
  edge: any;
  view?: string;
  data: any;
  restricted: boolean;
  onClose: () => void;
}) {
  const [tab, setTab] = useState(
    view === "underlay" || view.startsWith("logical-")
      ? "ip"
      : view === "evpn"
        ? "bgp"
        : "physical",
  );
  const ends = [
    edge.data.source_host +
      (edge.data.source_interface ? ":" + edge.data.source_interface : ""),
    edge.data.target_host +
      (edge.data.target_interface ? ":" + edge.data.target_interface : ""),
  ];
  const keys = ends.map(normalized);
  const matches = (data.connections || []).filter(
    (c: any) =>
      c.endpoints.length === 2 &&
      c.endpoints.every((e: string) => keys.includes(normalized(e))),
  );
  const hosts = [edge.data.source_host, edge.data.target_host];
  const ip = (data.ip_links || []).find(
    (link: any) =>
      link.endpoints.length === 2 &&
      link.endpoints.every((ep: string) => keys.includes(normalized(ep))),
  );
  const sessions = (data.bgp_sessions || []).filter(
    (s: any) =>
      s.endpoints.length === 2 &&
      s.endpoints.every((ep: any) => hosts.includes(ep.node)),
  );
  const diagnostics = (data.diagnostic_reviews || []).filter((d: any) => {
    const local = endpoint(d.local_endpoint);
    const peers = [d.observed_endpoint, d.configured_endpoint]
      .filter(Boolean)
      .map(endpoint);
    const pair = (d.link_endpoints || []).map(endpoint);
    return (
      (pair.length === 2 && pair.every((p: string) => keys.includes(p))) ||
      (keys.includes(local) &&
        peers.some((p: string) => keys.includes(p) && p !== local))
    );
  });
  const references = new Map(
    (data.model?.nodes || [])
      .filter((n: any) => n.data.reference)
      .map((n: any) => [n.data.hostname, n.data.reference]),
  );
  if (
    references.has(edge.data.source_host) ||
    references.has(edge.data.target_host)
  )
    return (
      <section aria-label="結線の詳細" className="alred-table-section">
        <h2>DCI 境界参照の詳細</h2>
        <p style={{ whiteSpace: "pre-wrap" }}>{edge.label}</p>
        <p>
          管理外
          PE・閉域の参照です。所属参照や片方向の観測から、物理直結・リンク
          Up・冗長性を保証しません。
        </p>
        <p>
          CONFLICT
          は登録した対向と保存済みの観測が一致しないことを示します。回線登録と対象ポートの
          description／LLDP を確認してください。
        </p>
        <Button variant="link" onClick={onClose}>
          結線の詳細を閉じる
        </Button>
      </section>
    );
  return (
    <section aria-label="結線の詳細" className="alred-table-section">
      <h2>結線の詳細</h2>
      <p>
        接続端点: {ends[0]} / {ends[1]}
      </p>
      <Button variant="link" onClick={onClose}>
        結線の詳細を閉じる
      </Button>
      <Tabs
        activeKey={tab}
        onSelect={(_, k) => setTab(String(k))}
        aria-label="リンク詳細の表示切替"
      >
        <Tab eventKey="physical" title={<TabTitleText>物理</TabTitleText>}>
          {view === "evpn" && (
            <p>
              EVPN
              の論理線から物理直結を特定できません。物理図の結線で確認してください。
            </p>
          )}
          <DetailTable
            label="物理 interface 状態"
            columns={[
              "端点",
              "Link",
              "Admin",
              "Status",
              "Duplex",
              "Speed",
              collectedAtLabel,
            ]}
            rows={matches.flatMap((link: any) =>
              link.endpoints.map((ep: string) => {
                const v = link.endpoint_details?.[ep];
                return [
                  ep,
                  v?.link_state?.operational_state,
                  v?.link_state?.admin_state,
                  v?.link_state?.status,
                  v?.operational_duplex,
                  v?.operational_speed,
                  v?.state_observed_at,
                ];
              }),
            )}
          />
          {!matches.length && <p>物理 Status：未取得</p>}
          {view !== "evpn" && (
            <Connections
              items={
                matches.length
                  ? matches
                  : [{ endpoints: ends, classification: "unknown" }]
              }
            />
          )}
        </Tab>
        <Tab
          eventKey="ip"
          title={
            <TabTitleText>
              {view.startsWith("logical-")
                ? "論理（VRF／VLAN）"
                : "IP（default VRF）"}
            </TabTitleText>
          }
        >
          {view.startsWith("logical-") && (
            <LogicalLink edge={edge} data={data} />
          )}
          {!view.startsWith("logical-") && (
            <>
              <p>
                保存 Config の設定整合です。ping
                や経路確認による到達性は未取得です。
              </p>
              {ip ? (
                <>
                  <p>
                    IP Status：
                    {
                      {
                        "matching-subnet": "同一サブネットの設定あり",
                        "different-subnet": "サブネット非一致（要確認）",
                        unknown: "未取得・解析不能",
                      }[ip.status as string]
                    }
                  </p>
                  <DetailTable
                    label="両端 IP 設定"
                    columns={["端点", "CIDR"]}
                    rows={ip.endpoints.map((ep: string, i: number) => [
                      ep,
                      ip.addresses[i].join(", "),
                    ])}
                  />
                </>
              ) : (
                <p>
                  IP Status：未取得。この論理線に対応する物理 interface
                  を推測しません。
                </p>
              )}
              <LogicalStateTable data={data} ends={ends} />
              <OspfTable data={data} hosts={hosts} ends={keys} />
            </>
          )}
        </Tab>
        <Tab eventKey="bgp" title={<TabTitleText>BGP／EVPN</TabTitleText>}>
          <p>
            生成時に保存されていた EVPN summary
            の観測結果です。現在の状態ではありません。
          </p>
          {!sessions.length && (
            <p>
              BGP Status：未取得。物理リンクの状態から Established
              と判定しません。
            </p>
          )}
          {sessions.map((session: any, i: number) => (
            <section key={i}>
              <h3>
                {session.endpoints
                  .map(
                    (ep: any) =>
                      `${ep.node} (${ep.address || "未解決"} / AS ${ep.local_as || "未解決"})`,
                  )
                  .join(" ↔ ")}
              </h3>
              <p>
                関係：{session.relationship} / 解決状態：
                {session.resolution_status}
              </p>
              <p>
                BGP Status：
                {session.state === "configured"
                  ? "未取得（設定情報のみ）"
                  : session.state}
              </p>
              <BgpTable sessions={[session]} />
              <p>
                観測方向数：
                {
                  new Set(
                    session.observations
                      .filter((o: any) => !o.configured)
                      .map((o: any) => o.observer),
                  ).size
                }{" "}
                / 2（両端）。片側の状態を対向側へ補いません。
              </p>
            </section>
          ))}
        </Tab>
      </Tabs>
      {tab === "physical" &&
        (diagnostics.length > 0 || edge.data.stroke === "#dc2626") && (
          <>
            <h3>不整合の理由・確認方法</h3>
            {restricted ? (
              <p>
                この参照範囲では診断詳細を公開していません。理由なし・正常を意味しません。
              </p>
            ) : diagnostics.length ? (
              diagnostics.map((d: any, i: number) => (
                <section key={d.id || d.diagnostic_id || i}>
                  <h4>
                    {d.classification} / {d.code}
                  </h4>
                  <p>{d.message}</p>
                  <p>
                    自機: {endpoint(d.local_endpoint)} / 観測した対向:{" "}
                    {endpoint(d.observed_endpoint) || "未取得"} / description
                    の対向: {endpoint(d.configured_endpoint) || "未取得"}
                  </p>
                  <p>
                    推奨確認:{" "}
                    {d.recommended_check ||
                      "接続情報・診断で根拠を確認してください。"}
                  </p>
                </section>
              ))
            ) : (
              <p>
                この結線に対応する診断理由は保存されていません。CONFLICT
                の理由を色だけで推測せず、接続情報・診断も確認してください。
              </p>
            )}
          </>
        )}
      <p>
        保存した収集時点の状態です。現在の状態を自動更新する表示ではありません。
      </p>
    </section>
  );
}
