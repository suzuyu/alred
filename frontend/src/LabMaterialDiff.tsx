import React, { useState } from "react";
import { Button, Alert } from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";
import { useLabNavigation } from "./LabNavigation";
import type { Lab } from "./VirtualLabs";

type Host = {
  scope: string;
  acquired_at: string | null;
  site: string | null;
  fabrics: string[] | null;
};
type Difference = {
  before: string;
  after: string;
  rows: {
    hostname: string;
    before: Host;
    after: Host;
    changed: Record<string, boolean | null>;
  }[];
  added: string[][][];
  absent: string[][][];
};
const scopes: Record<string, string> = {
  material: "資料内",
  missing: "未取得",
  excluded: "生成対象外",
  included: "生成対象",
};
const labels: Record<string, string> = {
  site: "Site",
  fabrics: "Fabric",
  config: "元 Config",
  startup: "変換後 Config",
};
function summary(host: Host) {
  if (host.scope === "missing") return "資料なし（削除未確認）";
  return [
    scopes[host.scope],
    host.acquired_at || "取得日時不明",
    host.site || "Site 不明",
    host.fabrics?.join("、") || "Fabric 不明",
  ].join(" ／ ");
}
export function MaterialResult({ data }: { data: Difference }) {
  return (
    <section aria-label="資料の比較結果" style={{ overflowWrap: "anywhere" }}>
      <p>
        基準 {data.before} ／ 比較先 {data.after}
      </p>
      <p>
        保存資料の比較です。片方の資料に含まれない機器・結線は削除と断定できません。
      </p>
      <p>
        結線　比較先のみ {data.added.length} 件 ／ 基準のみ {data.absent.length}{" "}
        件
      </p>
      {[...data.added, ...data.absent].map((edge, i) => (
        <p key={i}>
          {i < data.added.length ? "比較先のみ" : "基準のみ"}　
          {edge.map((end) => end.join(" ")).join(" ↔ ")}
        </p>
      ))}
      {data.rows.map((row) => (
        <details key={row.hostname}>
          <summary>
            {row.hostname}　
            {Object.entries(row.changed)
              .map(
                ([k, v]) =>
                  labels[k] +
                  (v === null ? " 判定不能" : v ? " 差異あり" : " 一致"),
              )
              .join(" ／ ")}
          </summary>
          <p>基準　{summary(row.before)}</p>
          <p>比較先　{summary(row.after)}</p>
        </details>
      ))}
    </section>
  );
}
export function CompareInput({
  lab,
  kind,
  source,
  generation,
}: {
  lab: Lab;
  kind: string;
  source: string;
  generation: string;
}) {
  const { request } = useLabNavigation();
  const [result, set] = useState<{ data: Difference; cli: string }>(),
    [error, fail] = useState(""),
    [busy, wait] = useState(false);
  const sequence = React.useRef(0);
  async function view() {
    const ticket = ++sequence.current;
    set(undefined);
    fail("");
    wait(true);
    try {
      const data = await request("projects/" + lab.id + "/lab-material-diff", {
        base: lab.current,
        source_project: source,
        kind,
        generation,
        request_key: crypto.randomUUID(),
      });
      if (ticket === sequence.current) set(data);
    } catch (e) {
      if (ticket === sequence.current) fail((e as Error).message);
    } finally {
      if (ticket === sequence.current) wait(false);
    }
  }
  React.useEffect(() => {
    const clear = () => {
      sequence.current++;
      set(undefined);
      fail("");
      wait(false);
    };
    window.addEventListener("blur", clear);
    document.addEventListener("visibilitychange", clear);
    return () => {
      clear();
      window.removeEventListener("blur", clear);
      document.removeEventListener("visibilitychange", clear);
    };
  }, [lab.id, lab.current, kind, source, generation]);
  return (
    <div>
      <Button variant="secondary" isDisabled={busy} onClick={view}>
        「{lab.name}」の採用資料と比較
      </Button>
      {error && <Alert isInline variant="danger" title={error} />}
      {result && (
        <>
          <MaterialResult data={result.data} />
          <CliCode label="比較の同等 CLI" code={result.cli} />
          <Button variant="link" onClick={() => set(undefined)}>
            比較を閉じる
          </Button>
        </>
      )}
    </div>
  );
}
export function CompareLabs({
  current,
  items,
}: {
  current: Lab;
  items: Lab[];
}) {
  const [peer, select] = useState("");
  const options = items.filter((i) => i.id !== current.id && !!i.current);
  const other = options.find((i) => i.id === peer);
  return options.length ? (
    <details>
      <summary>別ラボと保存資料を比較</summary>
      <label>
        比較先のラボ
        <select value={peer} onChange={(e) => select(e.target.value)}>
          <option value="">選択してください</option>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.name} ／ {o.current?.slice(0, 12)}
            </option>
          ))}
        </select>
      </label>
      {other?.current && (
        <CompareInput
          key={other.id + other.current}
          lab={current}
          source={other.id}
          generation={other.current}
          kind="lab"
        />
      )}
    </details>
  ) : null;
}
