import { VlanPolicyForm } from "./VlanPolicyForm";
import { AllocationYaml } from "./AllocationYaml";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
type Request = (path: string, body?: object) => Promise<any>;
export const vlanModes: Record<string, string> = {
  vpc_pair: "vPC ペアごと",
  device_group: "Device Group 内で統一",
  shared_groups: "複数グループで統一",
  fabric: "Fabric 全体で統一",
};
export function VlanSelection({
  policy,
  value,
  onChange,
}: {
  policy: any;
  value: any;
  onChange: (v: any) => void;
}) {
  return (
    <fieldset>
      <legend>VLAN の割当単位</legend>
      <p>用途：Overlay L2VNI 用。非 VNI の割当には使用しません。</p>
      <label>
        方式
        <FormSelect
          aria-label="VLAN の割当方式"
          value={value.mode || ""}
          onChange={(_, mode) => onChange(mode ? { mode } : {})}
        >
          <FormSelectOption value="" label="管理方針の既定を使用" />
          {Object.entries(vlanModes).map(([k, v]) => (
            <FormSelectOption key={k} value={k} label={v} />
          ))}
        </FormSelect>
      </label>
      {value.mode === "shared_groups" ? (
        <label>
          共通ルール
          <FormSelect
            aria-label="VLAN 共通ルール"
            value={value.shared_rule || ""}
            onChange={(_, v) => onChange({ mode: value.mode, shared_rule: v })}
          >
            <FormSelectOption value="" label="選択してください" />
            {Object.keys(policy.spec.shared_rules || {}).map((k) => (
              <FormSelectOption key={k} value={k} label={k} />
            ))}
          </FormSelect>
        </label>
      ) : (
        value.mode !== "fabric" && (
          <fieldset>
            <legend>グループ方針（複数選択可）</legend>
            <p>
              未選択なら対象から解決します。同じ機器が複数の方針に該当する場合は、使う方針を選択してください。
            </p>
            {Object.keys(policy.spec.group_policies || {}).map((k) => (
              <label key={k} style={{ display: "block" }}>
                <input
                  type="checkbox"
                  checked={(value.group_policies || []).includes(k)}
                  onChange={(event) =>
                    onChange({
                      ...value,
                      group_policies: event.target.checked
                        ? [...(value.group_policies || []), k]
                        : (value.group_policies || []).filter(
                            (name: string) => name !== k,
                          ),
                    })
                  }
                />{" "}
                {k}
              </label>
            ))}
          </fieldset>
        )
      )}
      <p>
        統一方式では、設定しないグループ内機器も同じ VLAN
        の保護対象です。番号と範囲は候補で確認できます。
      </p>
    </fieldset>
  );
}
export function VlanStatistics({ rows }: { rows: any[] }) {
  return (
    <div className="alred-table-scroll">
      <table className="alred-data-table">
        <caption>VLAN の使用・予約と空き数（重複を除いた番号数）</caption>
        <thead>
          <tr>
            <th>割当単位</th>
            <th>保護機器数</th>
            <th>利用可能番号数</th>
            <th>実機で使用</th>
            <th>予約・希望のみ</th>
            <th>空き</th>
            <th>不明</th>
            <th>使用率 / 占有率</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <th>
                {vlanModes[r.unit.mode] || r.unit.mode}
                <br />
                {r.unit.id.startsWith("pair:") ? "ペア" : r.unit.id}
              </th>
              <td>{r.unit.members.length}</td>
              <td>{r.eligible}</td>
              <td>{r.used}</td>
              <td>{r.held_only}</td>
              <td>{r.free ?? "未確認"}</td>
              <td>{r.unknown}</td>
              <td>
                {r.usage_percent == null
                  ? "未確認"
                  : `${r.usage_percent.toFixed(1)}% / ${r.occupancy_percent.toFixed(1)}%`}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.some((r) => !r.complete) && (
        <Alert
          isInline
          variant="warning"
          title="観測不足のため空き数を確定できません。Config を収集・登録して更新してください。"
        />
      )}
    </div>
  );
}
export function VlanPolicyPanel({
  project,
  scope,
  pools,
  request,
}: {
  project: string;
  scope: string;
  pools: any[];
  request: Request;
}) {
  const [fabric, setFabric] = useState(pools[0]?.fabric_id || ""),
    [data, setData] = useState<any>(null),
    [draft, setDraft] = useState<any>(null),
    [yamlDirty, setYamlDirty] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false),
    [impact, setImpact] = useState<any>(null),
    [tick, setTick] = useState(0),
    [selection, setSelection] = useState<any>({}),
    [stats, setStats] = useState<any>(null);
  const base = `projects/${project}/allocations`;
  useEffect(() => {
    let live = true;
    setData(null);
    setImpact(null);
    setStats(null);
    setError("");
    if (!fabric) return;
    void request(
      `${base}/vlan-policy/${fabric}?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (live) {
          setData(v);
          setDraft(v.document);
          setYamlDirty(false);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [project, scope, fabric, tick]);
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  const body = {
    scope_id: scope,
    fabric_id: fabric,
    settings: {
      document: draft,
      ...(impact ? { confirmation_hash: impact.confirmation_hash } : {}),
    },
    expected_revision: data?.revision,
    reason,
    current_password: password,
  };
  return (
    <section aria-label="VLAN 割当方針">
      <h2>VLAN プール・割当方針</h2>
      <p>
        Overlay L2VNI 用の VLAN
        範囲、グループの優先範囲、共通ルールを管理します。 VNI 番号と VRF の IP
        範囲は「VNI・IP 割当プール」で管理します。
      </p>
      <label>
        Fabric
        <FormSelect
          aria-label="割当方針の Fabric"
          isDisabled={busy}
          value={fabric}
          onChange={(_, v) => setFabric(v)}
        >
          {pools.map((p) => (
            <FormSelectOption
              key={p.fabric_id}
              value={p.fabric_id}
              label={p.fabric_name || p.fabric_id}
            />
          ))}
        </FormSelect>
      </label>
      {error && <Alert isInline variant="danger" title={error} />}{" "}
      {notice && <Alert isInline variant="success" title={notice} />}
      {data && (
        <>
          <p>
            状態：{data.configured ? "設定済み" : "未設定（新規 L2 割当は停止）"} /
            方針 revision：{data.document.metadata.revision}
          </p>
          <div className="alred-table-scroll">
            <table className="alred-data-table">
              <caption>保存済みグループ方針</caption>
              <thead>
                <tr>
                  <th>方針</th>
                  <th>Device Group</th>
                  <th>方式</th>
                  <th>範囲</th>
                  <th>共通ルール</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.document.spec.group_policies || {}).map(
                  ([k, v]: [string, any]) => (
                    <tr key={k}>
                      <th>{k}</th>
                      <td>{v.group_ref.name}</td>
                      <td>{vlanModes[v.default_mode]}</td>
                      <td>
                        {(
                          v.ranges || data.document.spec.fabric.default_ranges
                        ).join(", ")}
                      </td>
                      <td>{(v.shared_rules || []).join(", ") || "なし"}</td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
          {draft && (
            <>
              <VlanPolicyForm
                document={draft}
                groups={data.groups || []}
                disabled={!data.can_manage || busy || yamlDirty}
                onChange={(v) => {
                  setDraft(v);
                  setImpact(null);
                  setNotice("");
                }}
              />
              <AllocationYaml
                key={`${project}:${scope}:${fabric}`}
                value={draft}
                label="VLAN 割当方針"
                project={project}
                scope={scope}
                fabric={fabric}
                kind="vlan-policy"
                request={request}
                disabled={!data.can_manage || busy}
                onDirty={(v) => {
                  setYamlDirty(v);
                  setImpact(null);
                }}
                onChange={(v) => {
                  if (
                    ["project", "fabric", "revision"].some(
                      (k) => v.metadata[k] !== data.document.metadata[k],
                    )
                  )
                    throw Error(
                      "Project・Fabric・revision は変更できません。現在の対象の YAML を使用してください。",
                    );
                  setDraft(v);
                  setImpact(null);
                  setNotice("");
                }}
              />
            </>
          )}
          {data.can_manage && (
            <fieldset disabled={busy || yamlDirty}>
              <legend>方針の保存</legend>
              <label>
                変更理由
                <TextInput
                  aria-label="VLAN 方針の変更理由"
                  value={reason}
                  onChange={(_, v) => setReason(v)}
                />
              </label>
              <label>
                本人確認パスワード
                <TextInput
                  type="password"
                  autoComplete="current-password"
                  aria-label="VLAN 方針の本人確認"
                  value={password}
                  onChange={(_, v) => setPassword(v)}
                />
              </label>
              {(data.requires_impact || data.configured) && (
                <Button
                  variant="secondary"
                  isDisabled={!reason.trim()}
                  onClick={() =>
                    void act(async () =>
                      setImpact(
                        await request(base + "/vlan-policy-impact", {
                          ...body,
                          current_password: password || "preview",
                        }),
                      ),
                    )
                  }
                >
                  既存割当への影響を確認
                </Button>
              )}
              {data.requires_impact && !impact && (
                <Alert
                  isInline
                  variant="info"
                  title="保存前に既存割当への影響を確認してください。"
                >
                  初回設定でも旧方式の予約が残る場合は確認が必要です。番号・保護範囲・作業との紐付けを保持します。
                </Alert>
              )}
              {impact && (
                <div className="alred-table-scroll">
                  <table className="alred-data-table">
                    <caption>保護範囲の変更（機器設定は変更しません）</caption>
                    <thead>
                      <tr>
                        <th>割当参照</th>
                        <th>追加する保護対象</th>
                      </tr>
                    </thead>
                    <tbody>
                      {impact.changes.map((r: any) => (
                        <tr key={r.id}>
                          <td>{r.id}</td>
                          <td>{r.added_devices.join(", ") || "追加なし"}</td>
                        </tr>
                      ))}
                    </tbody>
                    {impact.changes.length === 0 && (
                      <tfoot>
                        <tr>
                          <td colSpan={2}>
                            変更する既存の保護範囲はありません。
                          </td>
                        </tr>
                      </tfoot>
                    )}
                  </table>
                  {(impact.retained_reservations || []).length > 0 && (
                    <>
                      <p>
                        次の旧方式の割当は、そのまま保持します。新しい割当時も重複を防止します。
                      </p>
                      <table className="alred-data-table">
                        <caption>
                          保持する既存割当（移行・解放は行いません）
                        </caption>
                        <thead>
                          <tr>
                            <th>予約 ID</th>
                            <th>状態</th>
                            <th>VLAN</th>
                            <th>保護対象</th>
                          </tr>
                        </thead>
                        <tbody>
                          {impact.retained_reservations.map((r: any) => (
                            <tr key={r.id}>
                              <td>{r.id}</td>
                              <td>
                                {{
                                  reserved: "予約中",
                                  bound: "計画に紐付け済み",
                                  inflight: "実行中",
                                  unknown: "結果不明",
                                  used: "使用済み",
                                }[r.state as string] || r.state}
                              </td>
                              <td>{r.vlans.join(", ") || "VLAN 割当なし"}</td>
                              <td>{r.devices.join(", ") || "なし"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </>
                  )}
                </div>
              )}
              <Button
                isDisabled={
                  !reason.trim() ||
                  !password ||
                  ((data.requires_impact || data.configured) && !impact)
                }
                onClick={() =>
                  void act(async () => {
                    await request(base + "/vlan-policy", body);
                    setNotice(
                      "VLAN 割当方針を保存しました。候補を再取得してください。",
                    );
                    setImpact(null);
                    setTick((t) => t + 1);
                  })
                }
              >
                確認した方針を保存
              </Button>
            </fieldset>
          )}
          {data.configured && (
            <>
              <h3>基本統計・番号の状態</h3>
              <VlanSelection
                policy={data.document}
                value={selection}
                onChange={(v) => {
                  setSelection(v);
                  setStats(null);
                }}
              />
              <Button
                variant="secondary"
                isDisabled={busy}
                onClick={() =>
                  void act(async () => {
                    const p = data.policy;
                    const groups = selection.shared_rule
                      ? p.spec.shared_rules[selection.shared_rule]?.groups
                      : selection.group_policies;
                    const ids = groups?.length
                      ? new Set(
                          groups.flatMap((g: string) => p.memberships[g] || []),
                        )
                      : null;
                    const targets = Object.keys(p?.devices || {}).filter(
                      (h) => !ids || ids.has(p.devices[h]),
                    );
                    setStats(
                      await request(base + "/vlan-statistics", {
                        scope_id: scope,
                        fabric_id: fabric,
                        targets,
                        selection,
                      }),
                    );
                  })
                }
              >
                保存済み Config から統計を更新
              </Button>
              {stats && (
                <>
                  <VlanStatistics rows={stats.statistics} />
                  <VlanNumbers rows={stats.statistics} />
                  <details>
                    <summary>番号の内訳・根拠</summary>
                    <pre>{JSON.stringify(stats, null, 2)}</pre>
                  </details>
                </>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

export function VlanAssociation({
  project,
  scope,
  fabric,
  ident,
  canEdit,
  request,
}: {
  project: string;
  scope: string;
  fabric: string;
  ident: string;
  canEdit: boolean;
  request: Request;
}) {
  const [data, setData] = useState<any>(null),
    [selection, setSelection] = useState<any>({}),
    [preview, setPreview] = useState<any>(null),
    [reason, setReason] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [saved, setSaved] = useState(false);
  const base = `projects/${project}/allocations`;
  useEffect(() => {
    let live = true;
    void request(
      `${base}/vlan-policy/${fabric}?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (live) {
          setData(v);
          const old = v.intents.find((i: any) => i.resource === ident);
          if (old) setSelection(old.selection);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [project, scope, fabric, ident]);
  async function run(commit = false) {
    setBusy(true);
    setError("");
    try {
      const v = await request(`${base}/vlan-associate/${ident}`, {
        scope_id: scope,
        fabric_id: fabric,
        selection,
        reason,
        ...(commit
          ? {
              expected_revision: preview.revision,
              confirmation_hash: preview.confirmation_hash,
            }
          : {}),
      });
      setPreview(v);
      setSaved(!!v.saved);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <details>
      <summary>VLAN の継続割当方針</summary>
      {error && <Alert isInline variant="danger" title={error} />}
      {data && (
        <>
          <p>
            {saved || data.intents.some((i: any) => i.resource === ident)
              ? "関連付け済み"
              : "未関連付け：Config の取込だけでは統一単位を推測しません。"}
          </p>
          {!data.configured ? (
            <p>
              IAM と管理 → IP・VNI・VLAN 管理 → VLAN
              割当方針で管理者が設定してください。
            </p>
          ) : (
            <>
              <p>
                既存番号を維持して保護範囲を確認します。この操作では機器設定を変更しません。
              </p>
              <fieldset disabled={!canEdit || busy}>
                <VlanSelection
                  policy={data.document}
                  value={selection}
                  onChange={(v) => {
                    setSelection(v);
                    setPreview(null);
                  }}
                />
                <label>
                  関連付けの理由
                  <TextInput
                    aria-label="VLAN 方針関連付けの理由"
                    value={reason}
                    onChange={(_, v) => setReason(v)}
                  />
                </label>
                <Button
                  variant="secondary"
                  isDisabled={!reason.trim()}
                  onClick={() => void run()}
                >
                  既存 VLAN と保護範囲を確認
                </Button>
                {preview && (
                  <>
                    <VlanStatistics rows={preview.statistics} />
                    <ul>
                      {preview.intent.claims.map((c: any) => (
                        <li key={c.id}>
                          VLAN {c.vlan}：保護対象 {c.members.length} 台 / 配置{" "}
                          {c.targets.length} 台
                        </li>
                      ))}
                    </ul>
                    <Button isDisabled={saved} onClick={() => void run(true)}>
                      確認した方針を関連付ける
                    </Button>
                  </>
                )}
              </fieldset>
            </>
          )}
        </>
      )}
      {saved && (
        <Alert
          isInline
          variant="success"
          title="継続割当方針を関連付けました"
        />
      )}
    </details>
  );
}
export function VlanExtension({
  project,
  scope,
  fabric,
  ident,
  request,
  onSelect,
}: {
  project: string;
  scope: string;
  fabric: string;
  ident: string;
  request: Request;
  onSelect: (v: any) => void;
}) {
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  return (
    <section aria-label="追加配置の割当確認">
      <p>
        新しい VLAN
        割当方針では未予約の候補を確認して計画へ渡し、承認申請で追加分を確保します。元の統一番号・既存保護は維持します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => {
          setBusy(true);
          setError("");
          void request(
            `projects/${project}/allocations/vlan-extension/${ident}`,
            { scope_id: scope, fabric_id: fabric },
          )
            .then((v) => {
              setValue(v);
              onSelect(v.candidate);
            })
            .catch((e) => {
              setError(e.message);
              onSelect(null);
            })
            .finally(() => setBusy(false));
        }}
      >
        追加配置の未予約候補を確認
      </Button>
      {value && (
        <>
          <p>未予約のまま計画へ引き継ぎます。</p>
          <ul>
            {Object.entries(value.candidate.segments[0].vlan_assignments).map(
              ([h, v]) => (
                <li key={h}>
                  {h}：VLAN {String(v)}
                </li>
              ),
            )}
          </ul>
          <VlanStatistics rows={value.statistics.flat()} />
        </>
      )}
    </section>
  );
}

export function VlanNumbers({ rows }: { rows: any[] }) {
  const [query, setQuery] = useState(""),
    [state, setState] = useState("all");
  const [open, setOpen] = useState(false);
  const entries: any[] = [];
  let count = 0;
  if (open)
    for (const r of rows) {
      const used = new Set(r.used_numbers),
        held = new Set(r.held_numbers),
        free = new Set(r.free_numbers),
        denied = new Set(r.denied_numbers);
      for (const n of r.unit.numbers) {
        if (query && !String(n).includes(query)) continue;
        const status = used.has(n)
          ? "実機で使用"
          : held.has(n)
            ? "予約・希望のみ"
            : free.has(n)
              ? "空き"
              : denied.has(n)
                ? "許可範囲外"
                : "未確認";
        if (state !== "all" && state !== status) continue;
        count++;
        if (entries.length < 100)
          entries.push({
            n,
            unit: r.unit.id,
            state: status,
            members: r.members || [],
          });
      }
    }
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>番号の内訳を表で確認</summary>
      <label>
        VLAN 番号で絞り込み
        <TextInput
          aria-label="統計の VLAN 番号検索"
          value={query}
          onChange={(_, v) => setQuery(v)}
        />
      </label>
      <label>
        状態
        <FormSelect
          aria-label="統計の VLAN 状態"
          value={state}
          onChange={(_, v) => setState(v)}
        >
          {[
            "all",
            "実機で使用",
            "予約・希望のみ",
            "空き",
            "未確認",
            "許可範囲外",
          ].map((v) => (
            <FormSelectOption
              key={v}
              value={v}
              label={v === "all" ? "すべて" : v}
            />
          ))}
        </FormSelect>
      </label>
      <p>{count} 件（先頭 100 件を表示）</p>
      <div className="alred-table-scroll">
        <table className="alred-data-table">
          <thead>
            <tr>
              <th>VLAN</th>
              <th>割当単位</th>
              <th>観測・占有状態</th>
              <th>保護範囲</th>
            </tr>
          </thead>
          <tbody>
            {entries.slice(0, 100).map((r, i) => (
              <tr key={i}>
                <td>{r.n}</td>
                <td>{r.unit}</td>
                <td>{r.state}</td>
                <td>{r.members.join(", ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
