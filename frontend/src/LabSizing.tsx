import React, { useState, useEffect } from "react";
import { Alert, Button } from "@patternfly/react-core";
import type { Composition, Device } from "./LabComposition";
import { plottedServers } from "./LabAttachment";
import { LabTargets } from "./LabTargets";
import { ReviewDiagram } from "./LabReview";
import { TopologyCanvas } from "./TopologyCanvas";
import { CliCode } from "./OfflineAnalysis";

type Request = (path: string, body?: object) => Promise<any>;
type Values = Record<string, number>;
export type Design = {
  hosts: string[];
  defaults: Values;
  overrides: Record<string, Values>;
  manual: Values;
  inherited: Record<string, Values>;
};

export function initialDesign(
  source: any,
  baseline: any,
  image: string,
  draft?: Design | null,
): Design {
  const config = source?.resource_defaults;
  const hosts =
    draft?.hosts ??
    (source?.hostnames ?? []).filter(
      (h: string) => !baseline || Object.hasOwn(baseline.hosts, h),
    );
  const manual = draft?.manual ?? {};
  const inherited: Record<string, Values> = Object.create(null);
  const standard = config?.n9kv;
  const defaults = baseline?.design?.defaults ?? {
    cpu: standard?.cpu,
    memory_mib: standard?.memory_mib,
    ...(config && Object.hasOwn(config.images, image)
      ? config.images[image]
      : {}),
  };
  if (config && !baseline) {
    for (const r of source.rows) {
      if (!Object.hasOwn(config.roles, r.role)) continue;
      const rule = Object.fromEntries(
        Object.entries<number>(config.roles[r.role]).filter(
          ([k]) => !Object.hasOwn(manual, k),
        ),
      );
      if (Object.keys(rule).length) inherited[r.hostname] = rule;
    }
  }
  return {
    hosts,
    defaults: { ...defaults, ...manual },
    manual,
    inherited,
    overrides: draft?.overrides ?? baseline?.design?.overrides ?? {},
  };
}
export function fixed(d: Design) {
  const overrides: Record<string, Values> = Object.create(null);
  for (const h of d.hosts) {
    const row = {
      ...d.inherited[h],
      ...(Object.hasOwn(d.overrides, h) ? d.overrides[h] : {}),
    };
    if (Object.keys(row).length) overrides[h] = row;
  }
  return { hosts: d.hosts, defaults: d.defaults, overrides };
}

export function LitePresets({
  presets,
  current,
  apply,
  disabled = false,
}: {
  presets: Record<string, Values>;
  current: Partial<Values>;
  apply: (v: Values) => void;
  disabled?: boolean;
}) {
  return (
    <>
      <div className="lab-actions">
        {Object.entries({ minimum: "最小構成", recommended: "推奨構成" }).map(
          ([id, label]) => {
            const v = presets[id];
            const active =
              current.cpu === v.cpu && current.memory_mib === v.memory_mib;
            return (
              <Button
                key={id}
                variant={active ? "primary" : "secondary"}
                aria-pressed={active}
                isDisabled={disabled}
                onClick={() => apply(v)}
              >
                {label}（{v.cpu} vCPU・{v.memory_mib / 1024} GiB）
              </Button>
            );
          },
        )}
      </div>
      <p>
        Nexus 9300v／9500v Lite
        の最小構成は基本起動向けです。使用機能に応じて推奨構成を選ぶか、数値を調整してください。通常版では
        Image の要件を別途確認してください。
      </p>
    </>
  );
}

export function Estimate({
  request,
  options,
  brief = false,
  report,
  reportRequired,
}: {
  request: Request;
  options: object;
  brief?: boolean;
  report?: (v: string) => void;
  reportRequired?: (v?: import("./LabBuild").Requirements) => void;
}) {
  const key = JSON.stringify(options);
  const [result, set] = useState<any>(null);
  useEffect(() => {
    let live = true;
    const timer = setTimeout(
      () =>
        request("lab-estimate", JSON.parse(key))
          .then((data) => {
            if (live) set({ key, data });
          })
          .catch((e) => {
            if (live) set({ key, error: e.message });
          }),
      160,
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [key]);
  useEffect(() => {
    const r = result?.key === key && result.data?.required;
    if (reportRequired && r) {
      const data = JSON.parse(key);
      const lines: string[] = [];
      let total = 0;
      function add(name: string, n: number, size: number) {
        if (!n) return;
        total += n * size;
        lines.push(name + "　" + n + " 台 × " + size + " GiB ＝ " + n * size + " GiB");
      }
      add("N9Kv", data.hosts?.length ?? data.count, data.resources.n9kv.disk_gib);
      add("Linux", data.linux, data.resources.linux.disk_gib);
      add("kind", data.kind, data.resources.kind.disk_gib);
      for (const [host, row] of Object.entries<Values>(data.ceos ?? {}))
        add("cEOS " + host, 1, row.disk_gib);
      reportRequired({...r, breakdown: total === r.docker_gib ? lines : undefined});
    } else reportRequired?.(undefined);
    report?.(
      r
        ? r.cpu +
            " vCPU ／ メモリ " +
            r.memory_mib / 1024 +
            " GiB ／ ディスク " +
            (r.docker_gib + r.execution_gib) +
            " GiB"
        : "未確認",
    );
  }, [key, result, report, reportRequired]);
  if (result?.key !== key)
    return (
      <div className="lab-estimate" aria-live="polite">
        <p>概算を更新中…</p>
        {brief && (
          <p>
            N9Kv
            の共通設定とロールで計算。生成条件で実行先の上限と比較できます。
          </p>
        )}
      </div>
    );
  if (result.error)
    return <Alert isInline variant="warning" title={result.error} />;
  const { required: r, remaining, below_default, cli } = result.data;
  const limits = (options as { limits?: Record<string, number> }).limits || {};
  const base =
    limits.cpu == null ? undefined : limits.cpu - (limits.reserve_cpu || 0);
  const demand = r.cpu + (limits.other_cpu || 0);
  const gi = (n: number) => Number((n / 1024).toFixed(2));
  return (
    <div className="lab-estimate" aria-live="polite">
      <p>
        <strong>
          合計の目安　{r.cpu} vCPU ／ メモリ {gi(r.memory_mib)} GiB ／ ディスク{" "}
          {r.docker_gib + r.execution_gib} GiB
        </strong>
      </p>
      {brief ? (
        <p>
          N9Kv の共通設定とロールで計算。生成条件で実行先の上限と比較できます。
        </p>
      ) : (
        <>
          {base !== undefined && remaining.cpu != null && (
            <p>
              CPU 基準 {base} ／ 計画上限 {remaining.cpu + demand} ／
              同居分を含む需要 {demand} vCPU　
              {remaining.cpu < 0
                ? "上限超過"
                : demand > base
                  ? "オーバーコミットを利用"
                  : "基準内"}
            </p>
          )}
          <p>
            Docker {r.docker_gib} GiB ／ 作業領域 {r.execution_gib}{" "}
            GiB。起動可否は起動前確認で判定します。
          </p>
          <div className="lab-actions">
            {Object.entries({
              cpu: "vCPU",
              memory_mib: "MiB メモリ",
              disk_gib: "GiB ディスク",
              ...(remaining.execution_gib != null
                ? { execution_gib: "GiB 作業領域" }
                : {}),
            }).map(([k, label]) => {
              const n = remaining[k];
              return (
                <strong
                  key={k}
                  style={
                    n < 0
                      ? {
                          color:
                            "var(--pf-t--global--color--status--danger--default)",
                        }
                      : {}
                  }
                >
                  {n == null
                    ? (
                        {
                          cpu: "CPU",
                          memory_mib: "メモリ",
                          disk_gib: "ディスク",
                        } as Record<string, string>
                      )[k] + " 上限未設定"
                    : (n < 0 ? "超過 " : "余裕 ") + Math.abs(n) + " " + label}
                </strong>
              );
            })}
          </div>
          {below_default && (
            <Alert
              isInline
              variant="warning"
              title="Lite の最小構成を下回る割当があります。使用する Image の起動要件を確認してください。"
            />
          )}
          <details>
            <summary>見積もりの同等 CLI</summary>
            <CliCode label="見積もり CLI" code={cli} />
          </details>
        </>
      )}
    </div>
  );
}

function numberField(
  label: string,
  value: number | undefined,
  change: (value: number | undefined) => void,
  minimum = 0,
  placeholder = "未設定",
) {
  return (
    <label key={label}>
      {label}{" "}
      <input
        style={{ width: "100%" }}
        aria-label={label}
        type="number"
        min={minimum}
        step={1}
        placeholder={placeholder}
        value={value ?? ""}
        onChange={(e) =>
          change(e.target.value === "" ? undefined : Number(e.target.value))
        }
      />
    </label>
  );
}

function preview(model: any, hosts: string[]) {
  const active = new Set(hosts);
  const edges = model.edges.filter(
    (e: any) =>
      active.has(e.data.source_host) && active.has(e.data.target_host),
  );
  const ports = new Set(edges.flatMap((e: any) => [e.source, e.target]));
  const keep = new Set<string>();
  for (const n of [...model.nodes].reverse()) {
    if (
      (active.has(n.data.hostname) && n.data.kind !== "interface") ||
      ports.has(n.id) ||
      keep.has(n.id)
    ) {
      keep.add(n.id);
      if (n.parentId) keep.add(n.parentId);
    }
  }
  return {
    ...model,
    nodes: model.nodes.filter((n: any) => keep.has(n.id)),
    edges,
  };
}

// Build estimate-only inputs. Never add draft hosts to the generation scope.
function estimateDevices(
  d: Design,
  nodes: Device[],
  presets: Record<string, Values>,
) {
  const design = fixed(d);
  const hosts = [...design.hosts];
  const used = new Set(hosts);
  const ceos: Record<string, Values> = Object.create(null);
  let pending = "";
  for (const node of nodes) {
    let name = node.hostname || node.id;
    while (used.has(name)) name = "_" + name;
    used.add(name);
    if (node.kind === "arista_ceos") {
      const { cpu, memory_mib } = node.allocation || {};
      if (!cpu || !memory_mib || !node.disk_gib)
        pending =
          "cEOS の vCPU・メモリ・ディスクを入力すると合計を表示します。";
      else ceos[name] = { cpu, memory_mib, disk_gib: node.disk_gib };
    } else {
      hosts.push(name);
      const assignment = {
        ...(node.preset ? presets[node.preset] : {}),
        ...node.allocation,
      };
      if (Object.keys(assignment).length) design.overrides[name] = assignment;
    }
  }
  const data = hosts.length
    ? { ...design, hosts, ...(Object.keys(ceos).length ? { ceos } : {}) }
    : { count: 0 };
  if (!hosts.length && nodes.length)
    pending = "再現する NW 機器を選択してください。";
  return { data, pending };
}

export function endpointCounts(composition: Composition | null, baseline: any) {
  return composition
    ? plottedServers(composition.spec.endpoints).reduce(
        (total, s) => {
          total[s.key === "kind_cluster_csv" ? "kind" : "linux"]++;
          return total;
        },
        { linux: 0, kind: 0 },
      )
    : baseline?.endpoints;
}

export function LabSizing({
  request,
  base,
  source,
  design: d,
  change,
  baseline,
  locked,
  fabric,
  reportLimits,
  initialLimits,
  reportEstimate,
  reportRequired,
  composition,
}: {
  composition: Composition | null;
  request: Request;
  base: string;
  source: any;
  design: Design;
  change: (v: Design) => void;
  baseline: any;
  locked: boolean;
  fabric: string;
  reportRequired?: (v?: import("./LabBuild").Requirements) => void;
  reportEstimate?: (v: string) => void;
  initialLimits?: Values;
  reportLimits?: (v: Values) => void;
}) {
  const [limits, limit] = useState<Values>(initialLimits ?? {});
  React.useEffect(() => {
    reportLimits?.(limits);
  }, [limits, reportLimits]);
  const [samples, save] = useState<any[]>([]);
  const [stamp, selectSample] = useState("");
  const [notice, inform] = useState("");
  const [listOnly, list] = useState(false);
  const [show, display] = useState(false);
  const [scope, choose] = useState("");
  const rows = source.rows.map((r: any) => ({
    ...r,
    fabric_ids: r.fabric_ids.length
      ? r.fabric_ids
      : (baseline?.hosts[r.hostname]?.fabrics ?? (fabric ? [fabric] : [])),
  }));
  const withSite = rows.filter((r: any) => r.site && r.site !== "UNKNOWN");
  const sites = new Set(withSite.map((r: any) => r.site));
  const fabrics = Array.from(
    new Set<string>(rows.flatMap((r: any) => r.fabric_ids)),
  ).map((id) => ({ id, name: id }));
  const active = new Set(d.hosts);
  const roles = Array.from(new Set<string>(rows.map((r: any) => r.role)));
  const members = rows
    .filter(
      (r: any) =>
        active.has(r.hostname) &&
        (scope === "role:" + r.role || scope === "host:" + r.hostname),
    )
    .map((r: any) => r.hostname);
  const graph = source.diagram;
  const { n9kv, linux, kind } = source.resource_defaults;
  const nodes = composition?.spec.nodes ?? [];
  const { data, pending } = estimateDevices(d, nodes, source.presets);
  const counts = endpointCounts(composition, baseline);
  const options = {
    resources: { n9kv, linux, kind },
    ...data,
    limits,
    linux: counts?.linux ?? 0,
    kind: counts?.kind ?? 0,
  };
  React.useEffect(() => {
    if (pending) {
      reportEstimate?.(pending);
      reportRequired?.();
    }
  }, [pending, reportEstimate]);
  function update(values: Record<string, number | undefined>) {
    const overrides = { ...d.overrides };
    if (!scope) {
      const manual = { ...d.manual };
      for (const [k, n] of Object.entries(values)) manual[k] = n ?? 0;
      change({ ...d, manual });
      return;
    }
    for (const name of members) {
      const row = { ...overrides[name] };
      for (const [k, n] of Object.entries(values)) {
        if (n == null) delete row[k];
        else row[k] = n;
      }
      if (Object.keys(row).length) overrides[name] = row;
      else delete overrides[name];
    }
    change({ ...d, overrides });
  }
  const resolved = fixed(d).overrides;
  const allocations = Object.entries(resolved);
  const current: Partial<Values> = {};
  for (const k of ["cpu", "memory_mib"]) {
    const values = new Set<number>(
      members.map((h: string) => resolved[h]?.[k] ?? d.defaults[k]),
    );
    current[k] = scope
      ? values.size === 1
        ? [...values][0]
        : undefined
      : d.defaults[k];
  }
  const partial = fabrics.filter((f) => {
    const group = rows.filter((r: any) => r.fabric_ids.includes(f.id));
    return (
      group.some((r: any) => active.has(r.hostname)) &&
      group.some((r: any) => !active.has(r.hostname))
    );
  });
  return (
    <section aria-label="生成範囲と規模" className="lab-sizing">
      <h2>生成範囲と規模</h2>
      <p>
        取込済み Package
        の確定結線を表示します。除外した機器も元資料に残ります。対向の設定は自動で削除しません。
      </p>
      <section aria-label="取込資料の所属情報">
        <strong>
          Site 数　{sites.size} ／ 未所属　{rows.length - withSite.length} 台
        </strong>
        {source.has_lab_groups ? (
          <p>
            Package に収録された所属情報を図と機器選択に使用します。生成先の
            Fabric は別に指定してください。
          </p>
        ) : (
          <p>
            この Package に収集元の所属情報は含まれていません。Site
            とロールは資料内の分類規則で判定し、Fabric
            は現行台帳または簡易入力から表示します。
          </p>
        )}
        {(!source.has_lab_groups || withSite.length !== rows.length) && (
          <p>
            収集元と同じ Site で選ぶには、収集元の台帳で所属を確認し、①
            資料の選択で「③ 生成条件に Site・ロール・Fabric を引き継ぐ」を選んで
            Package を作成し直し、再度取り込んでください。外部 Config
            から作成する場合は機器対応表に site を指定します。
          </p>
        )}
      </section>
      <div className="lab-sizing-summary">
        <p>
          見積もり対象　再現 NW {d.hosts.length} 台 ／ 追加 NW {nodes.length} 台
          ／ Linux {options.linux} 台 ／ kind {options.kind} ノード
        </p>
        {pending ? (
          <Alert isInline variant="info" title={pending} />
        ) : (
          <Estimate
            request={request}
            options={options}
            report={reportEstimate}
            reportRequired={reportRequired}
          />
        )}
        <details>
          <summary>自動集計の対象と単価</summary>
          <p>
            追加 NW は配置時、Linux と kind は結線の確定時または CSV
            の反映時に集計します。kind は control-plane と全 worker を数えます。
          </p>
          <p>
            N9Kv のディスクは 1 台 {n9kv.disk_gib} GiB、Linux は {linux.cpu}{" "}
            vCPU・{linux.memory_mib} MiB・{linux.disk_gib} GiB、kind は 1
            ノードあたり {kind.cpu} vCPU・{kind.memory_mib} MiB・{kind.disk_gib}{" "}
            GiB で計算します。
          </p>
        </details>
      </div>
      <LabTargets
        rows={rows}
        groups={[]}
        fabrics={fabrics}
        ids={{}}
        selected={d.hosts}
        change={(hosts) => change({ ...d, hosts })}
        diagram={graph}
        locked={locked}
        enabled
        loading={false}
        error=""
        refresh={() => {}}
        prompt=""
        listOnly={listOnly}
        toggleDiagram={() => list(!listOnly)}
        packaged
      />
      {!d.hosts.length && (
        <Alert
          isInline
          variant="warning"
          title="生成する機器を選択してください。"
        />
      )}
      {!!partial.length && (
        <p>
          一部を除外した Fabric　{partial.map((f) => f.id).join("、")}
          。必要な対向機器を確認してください。
        </p>
      )}
      {!!graph.model && !!d.hosts.length && (
        <>
          <Button variant="secondary" onClick={() => display(!show)}>
            {show ? "生成予定図を閉じる" : "生成予定図を表示"}
          </Button>
          {show && (
            <div>
              <p>
                生成予定図（選択した NW
                機器と両端を含む結線のみ。追加定義は生成結果で確認）
              </p>
              <TopologyCanvas
                model={preview(graph.model, d.hosts)}
                onHost={() => {}}
              />
            </div>
          )}
        </>
      )}
      <fieldset className="lab-allocations" disabled={locked}>
        <h3>N9Kv の割当</h3>
        <p>
          {baseline
            ? "公開済みの割当を引き継ぎました。"
            : "共通設定を反映しました。"}{" "}
          変更は今回のラボに適用します。
        </p>
        <div className="lab-actions">
          <label>
            変更対象{" "}
            <select value={scope} onChange={(e) => choose(e.target.value)}>
              <option value="">全体の既定</option>
              {roles.map((r) => (
                <option key={r} value={"role:" + r}>
                  ロール　{r}
                </option>
              ))}
              {d.hosts.map((h) => (
                <option key={h} value={"host:" + h}>
                  {h}
                </option>
              ))}
            </select>
          </label>
          {Object.entries({
            cpu: "1 台の vCPU",
            memory_mib: "1 台のメモリ (MiB)",
          }).map(([k, label]) => {
            return numberField(
              label,
              current[k],
              (v) => update({ [k]: v }),
              1,
              members.length ? "混在" : "対象なし",
            );
          })}
          {!scope && !!Object.keys(d.manual).length && (
            <Button variant="link" onClick={() => change({ ...d, manual: {} })}>
              {baseline ? "公開時の割当へ戻す" : "共通設定へ戻す"}
            </Button>
          )}
          {scope && (
            <Button
              variant="link"
              onClick={() => {
                const overrides = { ...d.overrides };
                for (const h of members) delete overrides[h];
                change({ ...d, overrides });
              }}
            >
              既定へ戻す
            </Button>
          )}
        </div>
        <LitePresets
          presets={source.presets}
          current={current}
          disabled={locked || (!!scope && !members.length)}
          apply={update}
        />
        <p>
          ロールは選択中の機器だけに適用します。個別指定は全体の既定より優先します。
        </p>
        {!!allocations.length && (
          <details>
            <summary>個別割当 {allocations.length} 台</summary>
            {allocations.map(([h, a]) => (
              <p key={h}>
                {h}　{a.cpu ?? d.defaults.cpu} vCPU ／{" "}
                {a.memory_mib ?? d.defaults.memory_mib} MiB
              </p>
            ))}
          </details>
        )}
        <h3>実行先の上限（任意）</h3>
        <div className="lab-actions">
          <Button
            variant="secondary"
            onClick={async () => {
              try {
                const values = await request(base + "/lab-capacity");
                save(values);
                inform(
                  values.length
                    ? ""
                    : "この Project で使える起動前確認の保存値はありません。",
                );
              } catch (e) {
                inform((e as Error).message);
              }
            }}
          >
            起動前確認の保存値を読み込む
          </Button>
          {samples.map((s) => (
            <Button
              key={s.id}
              variant="link"
              onClick={() => {
                limit(s.limits);
                selectSample(s.name + "　" + s.observed_at);
              }}
            >
              {s.name}　{s.observed_at} を使用
            </Button>
          ))}
          <Button
            variant="link"
            onClick={() => {
              limit({});
              selectSample("");
            }}
          >
            上限をクリア
          </Button>
        </div>
        <p>
          {notice} {stamp && "保存値　" + stamp + "（観測時の空き）"}
          　倍率は CPU
          の見積もりだけに使用します。観測時の空きに反映済みの同居分は重ねて入力しないでください。最新の空き容量は取得しません。別ディスクの場合だけ作業領域の上限を入力してください。
        </p>
        <div className="lab-actions">
          <label>
            CPU 計画倍率
            <select
              aria-label="CPU 計画倍率"
              value={limits.cpu_ratio ?? 1}
              onChange={(e) => {
                limit({ ...limits, cpu_ratio: Number(e.target.value) });
                selectSample("");
              }}
            >
              {[
                1,
                1.25,
                1.5,
                ...Array.from({ length: 63 }, (_, i) => i + 2),
              ].map((v) => (
                <option key={v} value={v}>
                  {v} 倍
                </option>
              ))}
            </select>
          </label>
          {Object.entries({
            cpu: "CPU 上限",
            memory_mib: "メモリ上限 (MiB)",
            disk_gib: "ディスク上限 (GiB)",
            execution_gib: "別作業領域 (GiB)",
            reserve_cpu: "予約 CPU",
            reserve_memory_mib: "予約メモリ (MiB)",
            reserve_disk_gib: "予約ディスク (GiB)",
            other_cpu: "同居ラボの CPU（未予約分）",
          }).map(([k, label]) =>
            numberField(label, limits[k], (v) => {
              const next = { ...limits };
              if (v == null) delete next[k];
              else next[k] = v;
              limit(next);
              selectSample("");
            }),
          )}
        </div>
      </fieldset>
    </section>
  );
}

export function GeneratedDiagram({
  auto = false,
  request,
  base,
  data,
  runtime,
}: {
  request: Request;
  base: string;
  data: any;
  runtime?: any;
  auto?: boolean;
}) {
  const [result, set] = useState<any>(null);
  async function show() {
          try {
            set(
              await request(
                base +
                  "/lab-endpoint-diagram?" +
                  new URLSearchParams({
                    lab_id: data.lab_id,
                    generation_id: data.generation_id,
                  }),
              ),
            );
          } catch (e) {
            set({ message: (e as Error).message });
          }
  }
  useEffect(() => { if (auto) void show(); }, [auto,base,data.lab_id,data.generation_id]);
  return (
    <div>
      {(!auto || result?.message) && <Button variant="secondary" onClick={show}>
        {runtime ? "稼働状況を構成図で確認" : auto ? "構成図を再取得" : "生成結果の構成図を表示"}
      </Button>}
      {auto && !result && <p role="status">構成図を取得中…</p>}
      {result?.message && <p>{result.message}</p>}
      {result &&
        !result.message &&
        (result.lab_id !== data.lab_id ||
          result.generation_id !== data.generation_id) && (
          <p role="alert">
            ラボまたは世代が一致しません。構成図を再取得してください。
          </p>
        )}
      {result?.generation_id &&
        result.generation_id === data.generation_id &&
        result.lab_id === data.lab_id && (
          <ReviewDiagram
            runtime={runtime}
            addresses={Object.fromEntries(
              (data.rows.length ? data.rows : (runtime?.nodes ?? [])).map(
                (r: any) => [r.hostname, r.ip ?? r.management_ip],
              ),
            )}
            model={result.model}
            plan={{ ...data, base, request }}
            hosts={data.rows.map((r: any) => r.hostname)}
          />
        )}
    </div>
  );
}
