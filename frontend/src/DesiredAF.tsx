import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
type Request = (path: string, body?: object) => Promise<any>;
const states: Record<string, string> = {
  unknown: "未確認",
  absent: "配置なし",
  unset: "AF 未設定／未指定",
};
const labels: Record<string, string> = { desired: "希望", observed: "観測" };
const fields = [
  ["import", "通常 RT：Import"],
  ["export", "通常 RT：Export"],
  ["import_evpn", "EVPN RT：Import"],
  ["export_evpn", "EVPN RT：Export"],
  ["advertise_l2vpn_evpn", "EVPN への広告"],
  ["redistribute_direct", "Connected の再配送"],
  ["redistribute_static", "Static の再配送"],
  ["maximum_paths_ibgp", "maximum-paths ibgp"],
];
function value(v: any, field: string, side: string) {
  if (v.state !== "configured") return states[v.state];
  const settings = v.settings;
  const item =
    field.includes("import") || field === "export" || field === "export_evpn"
      ? settings.route_targets?.[field]
      : settings[field];
  if (item == null) return side === "desired" ? "未指定" : "明示設定なし";
  if (Array.isArray(item)) return item.join(" / ");
  if (typeof item === "boolean") return item ? "あり" : "なし";
  if (typeof item === "object")
    return `${item.enabled ? "あり" : "なし"}${item.route_map ? ` / ${item.route_map}` : ""}`;
  return String(item);
}
function Pages({
  offset,
  total,
  change,
}: {
  offset: number;
  total: number;
  change: (n: number) => void;
}) {
  return (
    <div
      style={{
        display: "flex",
        gap: 12,
        alignItems: "center",
        flexWrap: "wrap",
      }}
    >
      <Button
        variant="secondary"
        isDisabled={!offset}
        onClick={() => change(Math.max(0, offset - 25))}
      >
        前へ
      </Button>
      <span>
        {total ? offset + 1 : 0}～{Math.min(offset + 25, total)} / {total} 件
      </span>
      <Button
        variant="secondary"
        isDisabled={offset + 25 >= total}
        onClick={() => change(offset + 25)}
      >
        次へ
      </Button>
    </div>
  );
}
function usePage(request: Request, path: string) {
  const currentRequest = useRef(request);
  currentRequest.current = request;
  const [data, setData] = useState<any>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setData(null);
    setError("");
    const timer = setTimeout(
      () =>
        currentRequest
          .current(path)
          .then((v) => {
            if (active) setData(v);
          })
          .catch((e) => {
            if (active) setError(e.message);
          }),
      150,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [path]);
  return { data, error };
}
function Members({ request, path }: { request: Request; path: string }) {
  const [query, setQuery] = useState(""),
    [offset, setOffset] = useState(0);
  const { data, error } = usePage(
    request,
    `${path}&member_query=${encodeURIComponent(query)}&member_offset=${offset}`,
  );
  return (
    <section aria-label="AF 対象機器">
      <TextInput
        aria-label="AF 対象機器を検索"
        value={query}
        onChange={(_, v) => {
          setQuery(v);
          setOffset(0);
        }}
      />
      {error && <Alert isInline variant="warning" title={error} />}
      {!data && !error && <p>対象機器を取得中…</p>}
      {data && (
        <>
          <div className="alred-table-scroll">
            <table className="alred-data-table" style={{ minWidth: 560 }}>
              <thead>
                <tr>
                  <th>機器</th>
                  <th>希望／観測の比較</th>
                  <th>取得日時（JST+9）</th>
                </tr>
              </thead>
              <tbody>
                {data.members.map((m: any) => (
                  <tr key={m.hostname}>
                    <td>{m.hostname}</td>
                    <td>
                      {
                        {
                          equal: "一致",
                          different: "差分あり",
                          unknown: "未確認",
                          unmanaged: "未取込",
                        }[m.status as string]
                      }
                    </td>
                    <td>
                      {m.collected_at
                        ? new Date(m.collected_at)
                            .toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" })
                            .replace(" ", "T")
                        : "未取得"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pages offset={offset} total={data.total} change={setOffset} />
        </>
      )}
    </section>
  );
}
export function BGPCell({ summaries }: { summaries: any }) {
  function describe(v: any) {
    if (v == null) return "明示値なし";
    if (typeof v === "boolean") return v ? "あり" : "なし";
    if (typeof v === "object")
      return v.enabled ? `あり (${v.route_map || "map 未指定"})` : "なし";
    return String(v);
  }
  return (
    <>
      {["ipv4", "ipv6"].map((af) => (
        <div key={af} style={{ minWidth: 260, marginBottom: 8 }}>
          <strong>{af === "ipv4" ? "IPv4" : "IPv6"}</strong>
          <div>
            EVPN 広告: {describe(summaries?.[af]?.bgp?.advertise_l2vpn_evpn)} ／
            iBGP paths: {describe(summaries?.[af]?.bgp?.maximum_paths_ibgp)}
          </div>
          <div>
            再配送 Connected:{" "}
            {describe(summaries?.[af]?.bgp?.redistribute_direct)}
          </div>
          <div>
            再配送 Static: {describe(summaries?.[af]?.bgp?.redistribute_static)}
          </div>
        </div>
      ))}
    </>
  );
}
export function AFCell({ summary, open }: { summary: any; open: () => void }) {
  if (!summary) return <span>未確認</span>;
  return (
    <div style={{ minWidth: 220 }}>
      <small>{labels[summary.side]}設定</small>
      <div>
        通常 RT　Import: {summary.rt.import} ／ Export: {summary.rt.export}
      </div>
      <div>
        EVPN RT　Import: {summary.rt.import_evpn} ／ Export:{" "}
        {summary.rt.export_evpn}
      </div>
      <div>
        {summary.patterns > 1
          ? `機器差あり・${summary.patterns} パターン`
          : "1 パターン"}{" "}
        ／ 観測未確認 {summary.observation_unknown} 台
      </div>
      <Button variant="link" onClick={open}>
        AF 詳細
      </Button>
    </div>
  );
}
export function DesiredAF({
  request,
  path,
  initialAF,
  resourceName,
  close,
}: {
  request: Request;
  path: string;
  initialAF: string;
  resourceName: string;
  close: () => void;
}) {
  const [af, setAF] = useState(initialAF),
    [view, setView] = useState("compare"),
    [query, setQuery] = useState(""),
    [status, setStatus] = useState(""),
    [offset, setOffset] = useState(0),
    [group, setGroup] = useState("");
  const base = `${path}&af=${af}&view=${view}&query=${encodeURIComponent(query)}&status=${status}`;
  const { data, error } = usePage(request, `${base}&offset=${offset}`);
  function reset() {
    setOffset(0);
    setGroup("");
  }
  return (
    <section
      aria-label="L3VNI AF 詳細"
      className="desired-af-detail"
      style={{
        border: "1px solid #ccc",
        borderRadius: 8,
        padding: 16,
        marginBlock: 16,
      }}
    >
      <h3>L3VNI AF 詳細：{resourceName}</h3>
      <Button variant="link" onClick={close}>
        AF 詳細を閉じる
      </Button>
      <p>
        共通値と機器別上書きを反映した実効設定です。設定パターンの違いは異常を意味しません。比較は保存済み
        Config に基づきます。
      </p>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        <FormSelect
          aria-label="AF を選択"
          value={af}
          onChange={(_, v) => {
            setAF(v);
            reset();
          }}
        >
          <FormSelectOption value="ipv4" label="IPv4" />
          <FormSelectOption value="ipv6" label="IPv6" />
        </FormSelect>
        <FormSelect
          aria-label="AF 表示元"
          value={view}
          onChange={(_, v) => {
            setView(v);
            reset();
          }}
        >
          {["compare", "desired", "observed"].map((v) => (
            <FormSelectOption
              key={v}
              value={v}
              label={v === "compare" ? "希望／観測を比較" : labels[v]}
            />
          ))}
        </FormSelect>
        <FormSelect
          aria-label="AF 比較で絞り込み"
          value={status}
          onChange={(_, v) => {
            setStatus(v);
            reset();
          }}
        >
          <FormSelectOption value="" label="すべて" />
          <FormSelectOption value="different" label="希望／観測に差分あり" />
          <FormSelectOption value="unknown" label="観測未確認" />
        </FormSelect>
        <TextInput
          aria-label="AF 設定・機器を検索"
          value={query}
          onChange={(_, v) => {
            setQuery(v);
            reset();
          }}
          placeholder="機器名・RT・route-map"
        />
      </div>
      {error && <Alert isInline variant="warning" title={error} />}
      {!data && !error && <p>AF 設定を取得中…</p>}
      {data && (
        <>
          <p>
            {data.total} パターン / 対象 {data.devices} 台（検索・絞込後）
          </p>
          {data.items.map((g: any, i: number) => (
            <section
              key={g.id}
              style={{ borderTop: "1px solid #ddd", paddingBlock: 12 }}
            >
              <h4>
                設定パターン {offset + i + 1} —{" "}
                {g.comparisons
                  .map(
                    (s: string) =>
                      ({
                        equal: "希望／観測一致",
                        different: "希望／観測に差分あり",
                        unknown: "観測未確認",
                        unmanaged: "未取込",
                      })[s],
                  )
                  .join(" / ")}
              </h4>
              <div className="alred-table-scroll">
                <table className="alred-data-table" style={{ minWidth: 560 }}>
                  <thead>
                    <tr>
                      <th>設定項目</th>
                      {Object.keys(g.values).map((s) => (
                        <th key={s}>{labels[s]}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {fields.map(([field, label]) => (
                      <tr key={field}>
                        <th>{label}</th>
                        {Object.entries(g.values).map(([s, v]) => (
                          <td
                            key={s}
                            style={{ overflowWrap: "anywhere", maxWidth: 500 }}
                          >
                            {value(v, field, s)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Button
                variant="link"
                onClick={() => setGroup(group === g.id ? "" : g.id)}
              >
                対象 {g.count} 台を{group === g.id ? "閉じる" : "表示"}
              </Button>
              {group === g.id && (
                <Members
                  key={`${base}:${g.id}`}
                  request={request}
                  path={`${base}&group_id=${g.id}`}
                />
              )}
            </section>
          ))}
          {!data.total && <p>条件に一致する設定はありません。</p>}
          <Pages
            offset={offset}
            total={data.total}
            change={(n) => {
              setOffset(n);
              setGroup("");
            }}
          />
        </>
      )}
    </section>
  );
}
