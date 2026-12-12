import React, { useEffect, useState } from "react";
import { Alert } from "@patternfly/react-core";

export function OverlayPreparationComparison({
  ident,
  file,
  request,
}: {
  ident: string;
  file: { id: string };
  request: (path: string) => Promise<any>;
}) {
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    void request(`jobs/${ident}/artifacts/${file.id}`)
      .then((response) => {
        const bytes = Uint8Array.from(atob(response.content_base64), (c) =>
          c.charCodeAt(0),
        );
        const data = JSON.parse(
          new TextDecoder("utf-8", { fatal: true }).decode(bytes),
        );
        if (data.kind !== "OverlayPreparationComparison")
          throw new Error("計画比較の形式を確認してください。");
        if (active) setValue(data);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [ident, file.id]);
  return (
    <section aria-label="準備計画との差分">
      <h3>準備計画との差分</h3>
      {error && <Alert isInline variant="danger" title={error} />}
      {!value && !error && <p role="status">差分を確認しています…</p>}
      {value && (
        <>
          <p>
            比較元：{value.source_change_id} ／ 作成日時：{value.prepared_at}
          </p>
          <p>
            自動生成した change ID
            コメントだけを比較から除外しています。原本は保持されます。 新しい
            before に基づく投入・切り戻し Config
            です。有効な事前承認と差分がなければ、作業前チェックで承認を引き継げます。差分がある場合は再承認してください。
          </p>
          <table className="account-table">
            <thead>
              <tr>
                <th>機器</th>
                <th>比較結果</th>
              </tr>
            </thead>
            <tbody>
              {value.devices.map((v: any) => (
                <tr key={v.hostname}>
                  <td>{v.hostname}</td>
                  <td>{v.changed ? "変更あり" : "差分なし"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {value.input_diff && (
            <details>
              <summary>入力の差分</summary>
              <pre>{value.input_diff}</pre>
            </details>
          )}
          {value.devices
            .filter((v: any) => v.changed)
            .map((v: any) => (
              <details key={v.hostname} open>
                <summary>{v.hostname} の差分</summary>
                <h4>投入 Config</h4>
                <pre>{v.forward_diff || "差分なし"}</pre>
                <h4>切り戻し Config</h4>
                <pre>{v.rollback_diff || "差分なし"}</pre>
              </details>
            ))}
        </>
      )}
    </section>
  );
}
