import React, { useState } from "react";
import { Alert, Button, Checkbox, TextInput } from "@patternfly/react-core";

/** Review-only ownership registration; never starts a device operation. */
export function DesiredAuxiliary({
  review,
  required,
  request,
  endpoint,
  scope,
  onChange,
  download,
}: {
  review: any;
  required: boolean;
  request: (path: string, body?: object) => Promise<any>;
  endpoint: string;
  scope: string | null;
  onChange: (value: any) => void;
  download: (text: string, filename: string) => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [page, setPage] = useState(0);
  const report = review.auxiliary_routes;
  if (!report) {
    if (!required) return null;
    return (
      <section aria-label="補助 static route の確認">
        <h3>補助 static route</h3>
        <Alert
          isInline
          variant="warning"
          title="補助経路の情報を取得できませんでした。"
        >
          API から補助経路の情報が返っていません。経路が 0
          件という意味ではありません。 WebUI
          の更新後もサーバーが旧版で動作していないか確認してください。
          実行中の作業がないことを確認して WebUI
          を再起動し、画面を再読み込みして 「投入・切り戻し Config
          の生成確認」を実行してください。既存関係の再取込は不要です。
        </Alert>
      </section>
    );
  }
  const routes = report.routes;
  const refs = (items: any[]) =>
    items.length
      ? items
          .map(
            (r: any) => `${r.hostname}: ${r.vrf} ← ${r.peer_vrf} (${r.type})`,
          )
          .join("\n")
      : "利用関係なし";
  return (
    <section aria-label="補助 static route の確認">
      <h3>補助 static route</h3>
      <p>
        保存 Config
        に基づく削除・保持の確認です。専用用途を登録した経路だけが削除対象になります。登録は機器設定を変更しません。
      </p>
      <p>
        管理 revision：{report.registry.revision} ／ {routes.length} 件
      </p>
      {routes.length > 50 && (
        <p>
          <Button
            variant="secondary"
            isDisabled={page === 0 || busy}
            onClick={() => setPage(page - 1)}
          >
            前の 50 件
          </Button>{" "}
          {page * 50 + 1}～{Math.min(routes.length, (page + 1) * 50)} /{" "}
          {routes.length} 件{" "}
          <Button
            variant="secondary"
            isDisabled={(page + 1) * 50 >= routes.length || busy}
            onClick={() => setPage(page + 1)}
          >
            次の 50 件
          </Button>
        </p>
      )}
      {routes.length === 0 ? (
        <p>今回の関係変更に対応する補助 static route はありません。</p>
      ) : (
        <div
          className="alred-table-scroll desired-table-scroll"
          role="region"
          tabIndex={0}
          aria-label="補助経路の表（横にスクロールできます）"
          style={{ overflowX: "auto" }}
        >
          <table
            className="alred-data-table desired-table"
            style={{ minWidth: 900 }}
            aria-label="補助 static route 一覧"
          >
            <thead>
              <tr>
                {[
                  "管理対象の選択",
                  "機器 / 起点 VRF",
                  "AF / prefix / 出口",
                  "管理状態",
                  "判定・理由",
                  "利用関係",
                ].map((x) => (
                  <th key={x}>{x}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {routes
                .slice(page * 50, (page + 1) * 50)
                .map((r: any, i: number) => (
                  <tr key={r.id + ":" + i}>
                    <td>
                      <Checkbox
                        id={`aux-${page * 50 + i}`}
                        aria-label={`${r.hostname} ${r.prefix} を管理対象に選択`}
                        isChecked={selected.includes(r.id)}
                        isDisabled={busy || !r.eligible || r.managed}
                        onChange={(_, checked) => {
                          setSelected(
                            checked
                              ? [...selected, r.id]
                              : selected.filter((id) => id !== r.id),
                          );
                          setConfirmed(false);
                        }}
                      />
                    </td>
                    <td>
                      {r.hostname}
                      <br />
                      {r.vrf}
                    </td>
                    <td>
                      {r.address_family}
                      <br />
                      {r.prefix}
                      <br />
                      {r.interface}
                    </td>
                    <td>
                      <span>{r.managed ? "登録済み" : "未登録"}</span>
                      {r.managed && (
                        <details>
                          <summary>登録根拠</summary>
                          <p>{report.registry.routes[r.id].reason}</p>
                          <p>
                            確認日時（JST+9）：
                            {new Date(report.registry.routes[r.id].confirmed_at)
                              .toLocaleString("sv-SE", {
                                timeZone: "Asia/Tokyo",
                              })
                              .replace(" ", "T")}
                          </p>
                          <code>{r.command}</code>
                        </details>
                      )}
                    </td>
                    <td>
                      <strong>
                        {
                          (
                            {
                              DELETE: "削除候補",
                              KEEP: "保持",
                              UNKNOWN: "判定不能・保持",
                            } as any
                          )[r.decision]
                        }
                      </strong>
                      <p>{r.reason}</p>
                      {r.unknown_reasons.length > 0 && (
                        <details>
                          <summary>
                            保持の根拠（{r.unknown_reasons.length} 件）
                          </summary>
                          <ul>
                            {r.unknown_reasons.map((x: string) => (
                              <li key={x}>{x}</li>
                            ))}
                          </ul>
                        </details>
                      )}
                    </td>
                    <td>
                      <details>
                        <summary>
                          変更前 {r.before_consumers.length} ／ 変更後{" "}
                          {r.after_consumers.length}
                        </summary>
                        <p>変更前</p>
                        <pre style={{ whiteSpace: "pre-wrap" }}>
                          {refs(r.before_consumers)}
                        </pre>
                        <p>変更後</p>
                        <pre style={{ whiteSpace: "pre-wrap" }}>
                          {refs(r.after_consumers)}
                        </pre>
                      </details>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      )}
      {routes.some((r: any) => r.eligible && !r.managed) && (
        <div style={{ marginTop: 16 }}>
          <Checkbox
            id="aux-exclusive"
            label="選択経路はルートリーク専用で、通常通信・外部接続など他用途には不要と確認しました"
            isChecked={confirmed}
            isDisabled={busy || !selected.length}
            onChange={(_, v) => setConfirmed(v)}
          />
          <label htmlFor="aux-reason">補助経路の管理理由（必須）</label>
          <TextInput
            id="aux-reason"
            value={reason}
            maxLength={1000}
            isDisabled={busy}
            onChange={(_, v) => setReason(v)}
          />
          <Button
            isDisabled={
              busy || !confirmed || !selected.length || !reason.trim()
            }
            isLoading={busy}
            onClick={async () => {
              setBusy(true);
              setError("");
              try {
                const value = await request(
                  endpoint + "/auxiliary-management",
                  {
                    scope_id: scope,
                    review_hash: review.hash,
                    route_ids: selected,
                    reason,
                    confirm_exclusive: true,
                  },
                );
                onChange(value);
              } catch (e) {
                setError(String(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            選択した補助経路の管理を開始
          </Button>
          {error && <Alert isInline variant="danger" title={error} />}
        </div>
      )}
      <Button
        variant="link"
        onClick={() =>
          download(
            JSON.stringify(review, null, 2),
            "auxiliary-config-review.json",
          )
        }
      >
        補助経路・Config のレビュー資料を取得
      </Button>
    </section>
  );
}
