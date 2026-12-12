import React from "react";
import { Alert, Title } from "@patternfly/react-core";

export function LabStartInspectionResult({ data }: { data: any }) {
  return (
    <section aria-label="起動前確認の結果">
      <Title headingLevel="h3">起動前確認の結果</Title>
      <Alert
        isInline
        variant={data.state === "NO_EXISTING_RUNTIME" ? "info" : "warning"}
        title={
          data.state === "NO_EXISTING_RUNTIME"
            ? "対象 Lab の既存 container はありません"
            : "対象 Lab の既存 container があります。再 deploy 前に更新・停止範囲を確認してください"
        }
      >
        起動・Image 導入・pull・binding は実行していません。環境と Image
        の確認は起動許可ではありません。
      </Alert>
      <p>確認日時: {data.observed_at}</p>
      <p>
        Containerlab: {data.environment.containerlab_version} / Docker:{" "}
        {data.environment.docker_server_version}
      </p>
      <div style={{ overflowX: "auto" }}>
        <table
          className="account-table"
          aria-label="起動前に確認した node と Image"
        >
          <thead>
            <tr>
              <th scope="col">ホスト名</th>
              <th scope="col">kind</th>
              <th scope="col">Image / TAG</th>
              <th scope="col">確認した完全 Image ID</th>
              <th scope="col">Platform</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(data.images.nodes).map(
              ([host, value]: [string, any]) => {
                const image = data.images.images[value.reference];
                return (
                  <tr key={host}>
                    <td>{host}</td>
                    <td>{value.kind}</td>
                    <td>{value.reference}</td>
                    <td style={{ overflowWrap: "anywhere" }}>{image.id}</td>
                    <td>{`${image.os}/${image.architecture}${image.variant ? "/" + image.variant : ""}`}</td>
                  </tr>
                );
              },
            )}
          </tbody>
        </table>
      </div>
      <p>
        現在の runtime: {data.runtime.state} / 検出 node 数:{" "}
        {data.runtime.nodes.length}
      </p>
      {!!data.runtime_image_mismatches?.length && (
        <Alert isInline variant="warning" title="既存 container の Image が今回の起動候補と異なります">
          <p>今回の TAG が参照する Image と、稼働中の container の Image ID を比較した結果です。自動で更新・再起動はしません。</p>
          <div style={{ overflowX: "auto" }}>
            <table className="account-table" aria-label="既存 container と起動候補の Image 差分">
              <thead><tr><th scope="col">ホスト名</th><th scope="col">既存 container の Image ID</th><th scope="col">今回の起動候補 Image ID</th></tr></thead>
              <tbody>{data.runtime_image_mismatches.map((item: any) => (
                <tr key={item.hostname}><td>{item.hostname}</td><td style={{ overflowWrap: "anywhere" }}>{item.observed_image_id}</td><td style={{ overflowWrap: "anywhere" }}>{item.expected_image_id}</td></tr>
              ))}</tbody>
            </table>
          </div>
        </Alert>
      )}
      <details>
        <summary>確認したソース</summary>
        <p style={{ overflowWrap: "anywhere" }}>
          Topology SHA-256: {data.context.topology_sha256}
        </p>
        <p style={{ overflowWrap: "anywhere" }}>
          Docker daemon: {data.images.daemon_id}
        </p>
      </details>
      <Alert
        isInline
        variant="warning"
        title="手動起動直前に再確認してください"
      >
        {data.warnings.map((warning: string) => (
          <p key={warning}>{warning}</p>
        ))}
        外部 CLI は元の topology を使用します。この確認後の TAG 差替えや、他 Lab
        との subnet・port・資源競合は防止できません。
      </Alert>
    </section>
  );
}
