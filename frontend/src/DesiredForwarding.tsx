import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { DesiredPlan } from "./DesiredPlan";
import { yaml } from "./yamlText";

/** Resolve Before conditions, then use the existing explicit planning flow. */
export function DesiredForwarding({
  project,
  fabric,
  scope,
  candidate,
  request,
}: {
  project: string;
  fabric: string;
  scope: string;
  candidate: any;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const base = `projects/${project}/desired/${fabric}`;
  const [rows, setRows] = useState<any[]>([]);
  const [items, setItems] = useState<any[]>([]);
  const [before, setBefore] = useState("");
  const [communicationRequired, setCommunicationRequired] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const latestRequest = useRef(request);
  useEffect(() => {
    latestRequest.current = request;
  }, [request]);
  useEffect(() => {
    let live = true;
    setBusy(true);
    setError("");
    setResult(null);
    setBefore("");
    Promise.all([
      latestRequest.current(
        `${base}/candidates/${candidate.id}/forwarding-requirements?scope_id=${encodeURIComponent(scope)}`,
      ),
      latestRequest.current(
        `projects/${project}/health-before-candidates?scope_id=${encodeURIComponent(scope)}`,
      ),
    ])
      .then(([required, candidates]) => {
        if (!live) return;
        setCommunicationRequired(required.communication_required === true);
        setRows(
          required.items.map((r: any) => ({
            ...r,
            address: "",
            source: r.suggested_source_vrf || "",
          })),
        );
        setItems(
          candidates.items.filter(
            (v: any) =>
              v.input_source === "device" &&
              v.profiles.includes("nxos-route-leak"),
          ),
        );
        setPage(0);
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setBusy(false);
      });
    return () => {
      live = false;
    };
  }, [project, base, scope, candidate.id, refresh]);
  function update(index: number, values: object) {
    setRows((old) =>
      old.map((r, i) => (i === index ? { ...r, ...values } : r)),
    );
    setResult(null);
  }
  async function resolve() {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const destinations = rows.map((r) => ({
        host: r.host,
        vrf: r.vrf,
        address: r.address.trim(),
        after:
          r.source === "__absent__"
            ? { mode: "no_route" }
            : { mode: "observed", source_vrf: r.source },
      }));
      // The same representative may cover multiple changed prefix ranges.
      const unique = [
        ...new Map(destinations.map((r) => [JSON.stringify(r), r])).values(),
      ];
      setResult(
        await request(`${base}/forwarding-review`, {
          scope_id: scope,
          before_job: before,
          candidate_id: candidate.id,
          forwarding_request: {
            version: 1,
            communication_required: communicationRequired,
            destinations: unique,
          },
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="ルートリークの FIB 確認条件">
      <Title headingLevel="h3">FIB 確認条件のレビュー</Title>
      <p>
        確認する端点の IP を指定し、変更後に期待する転送先を Before
        の観測から確認します。切り戻し条件は対象 VRF の Before
        から取得します。機器へ接続せず、候補や管理状態も変更しません。
      </p>
      <Alert
        isInline
        variant="info"
        title="FIB 条件を確認してから実行計画を作成します"
      >
        ヘッダーで同じ Fabric の変更予約を取得し、その後に全機器の Before
        を収集してください。 この確認だけでは設定投入や ping
        は実行しません。条件確認後、下の計画作成へ進めます。
      </Alert>
      {communicationRequired && <p>ラボ受入では After と切り戻し後の実通信試験が必須です。確認後に工程別の許可・禁止件数と端点を確認してください。</p>}
      <label>
        nxos-route-leak を含む作業 Before（取得日時 JST+9）
        <FormSelect
          aria-label="FIB 条件の Before"
          value={before}
          isDisabled={busy}
          onChange={(_, v) => {
            setBefore(v);
            setResult(null);
          }}
        >
          <FormSelectOption value="" label="Before を選択してください" />
          {items.map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.change_id} / ${new Date(v.completed_at).toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" }).replace(" ", "T")} / ${v.assessment}`}
            />
          ))}
        </FormSelect>
      </label>
      <Button
        variant="link"
        isDisabled={busy}
        onClick={() => setRefresh((v) => v + 1)}
      >
        FIB の入力と Before 候補を再取得
      </Button>
      {!busy && !items.length && (
        <p>
          利用できる Before がありません。対象 Fabric 全機器で nxos-route-leak
          の作業 Before を収集してください。
        </p>
      )}
      <p>
        同じ prefix の宛先 IP は「同じ prefix
        に反映」でまとめて入力できます。After の参照元 VRF
        は変更後の期待値であり、到達性の保証ではありません。削除後の不在は明示選択してください。
      </p>
      <div
        className="alred-table-scroll"
        role="region"
        aria-label="FIB 確認条件の表"
        tabIndex={0}
      >
        <table className="alred-data-table" style={{ minWidth: 850 }}>
          <thead>
            <tr>
              {[
                "機器",
                "確認 VRF",
                "AF / prefix",
                "宛先 IP",
                "After の転送意図",
              ].map((v) => (
                <th key={v} scope="col">
                  {v}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(page * 25, page * 25 + 25).map((r, i) => {
              const index = page * 25 + i,
                label = `${r.host} / ${r.vrf} / ${r.prefix}`;
              return (
                <tr key={label}>
                  <td>{r.host}</td>
                  <td>{r.vrf}</td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    {r.af}
                    <br />
                    {r.prefix}
                  </td>
                  <td>
                    <TextInput
                      aria-label={`宛先 IP: ${label}`}
                      value={r.address}
                      isDisabled={busy}
                      onChange={(_, v) => update(index, { address: v })}
                    />
                    <Button
                      variant="link"
                      isDisabled={busy || !r.address.trim()}
                      onClick={() => {
                        setRows((old) =>
                          old.map((x) =>
                            x.prefix === r.prefix && x.af === r.af
                              ? { ...x, address: r.address }
                              : x,
                          ),
                        );
                        setResult(null);
                      }}
                    >
                      同じ prefix に反映
                    </Button>
                  </td>
                  <td>
                    <FormSelect
                      aria-label={`After の転送意図: ${label}`}
                      value={r.source}
                      isDisabled={busy}
                      onChange={(_, v) => update(index, { source: v })}
                    >
                      <FormSelectOption value="" label="選択してください" />
                      {r.source_vrfs.map((v: string) => (
                        <FormSelectOption
                          key={v}
                          value={v}
                          label={`${v} の観測 path`}
                        />
                      ))}
                      <FormSelectOption
                        value="__absent__"
                        label="経路なしを期待（明示指定）"
                      />
                    </FormSelect>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <Button
        variant="secondary"
        isDisabled={busy || page === 0}
        onClick={() => setPage((v) => v - 1)}
      >
        FIB 入力の前のページ
      </Button>
      <span>
        {" "}
        {rows.length ? page * 25 + 1 : 0}〜
        {Math.min(rows.length, (page + 1) * 25)} / {rows.length} 件{" "}
      </span>
      <Button
        variant="secondary"
        isDisabled={busy || (page + 1) * 25 >= rows.length}
        onClick={() => setPage((v) => v + 1)}
      >
        FIB 入力の次のページ
      </Button>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        isDisabled={
          busy ||
          !before ||
          !rows.length ||
          rows.some((r) => !r.address.trim() || !r.source)
        }
        onClick={() => void resolve()}
      >
        Before から FIB 条件を解決して確認
      </Button>
      {result && (
        <section aria-label="解決した FIB 条件">
          <Title headingLevel="h4">After と切り戻し後の期待値（未承認）</Title>
          {result.forwarding_verification.communication_plan && (
            <div aria-label="必須の通信試験">
              <strong>必須の通信試験</strong>
              {Object.entries(result.forwarding_verification.communication_plan.phases).map(([phase, entries]) => {
                const tests = entries as { expectation: string }[];
                return <p key={phase}>{phase === "after" ? "After" : "切り戻し後"}　許可 {tests.filter(p => p.expectation === "allowed").length} 件 ／ 禁止 {tests.filter(p => p.expectation === "forbidden").length} 件</p>;
              })}
              <p>端点・宛先 IP・往復の試験条件は下の YAML で確認できます。</p>
            </div>
          )}
          <div className="alred-table-scroll">
            <table className="alred-data-table">
              <thead>
                <tr>
                  {[
                    "工程",
                    "機器 / VRF",
                    "宛先 IP",
                    "必要 module",
                    "期待転送先",
                  ].map((v) => (
                    <th key={v} scope="col">
                      {v}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {["after", "rollback"].flatMap((phase) =>
                  result.forwarding_verification.phases[phase]
                    .slice(0, 100)
                    .map((t: any) => (
                      <tr key={`${phase}:${t.host}:${t.vrf}:${t.address}`}>
                        <td>{phase === "after" ? "After" : "切り戻し後"}</td>
                        <td>
                          {t.host}
                          <br />
                          {t.vrf}
                        </td>
                        <td>{t.address}</td>
                        <td>{t.modules.join(", ")}</td>
                        <td>
                          {t.expectation === "no_route"
                            ? "経路なし"
                            : t.paths.map((p: any, i: number) => (
                                <div key={i}>
                                  {p.action} / {p.interface} /{" "}
                                  {p.next_hop || "—"} / 解決 VRF:{" "}
                                  {p.resolution_vrf || "—"}
                                </div>
                              ))}
                        </td>
                      </tr>
                    )),
                )}
              </tbody>
            </table>
          </div>
          <p>
            各工程の先頭 100 件を表示します。全件と根拠は以下の YAML
            で確認できます。
          </p>
          <details>
            <summary>入力・解決条件・根拠の YAML（未承認）</summary>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {yaml(result)}
            </pre>
          </details>
          <DesiredPlan
            key={result.hash + ":" + result.before_job}
            project={project}
            scope={scope}
            candidate={candidate}
            request={request}
            fixedForwarding={result}
            fixedBefore={items.find((item) => item.id === result.before_job)}
          />
        </section>
      )}
    </section>
  );
}
