import { cidrBound } from "./LabNetworkInput";
import type { View as IpamSnapshot } from "./ipamModel";
import { IpamView } from "./IpamView";
import { AllocationYaml } from "./AllocationYaml";
import { VlanPolicyPanel, VlanSelection, VlanStatistics } from "./VlanPolicy";
import { CliCode } from "./OfflineAnalysis";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Tab,
  Tabs,
  TabTitleText,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import type { Segment, Routing } from "./OverlayResources";

type Request = (path: string, body?: object) => Promise<any>;
type VRFPool = {
  id: string;
  name: string;
  address_space_id?: string;
  address_space_name?: string;
  l3vni?: number | null;
  ipv4_ranges: string[];
  ipv4_exclusions: string[];
  ipv6_ranges: string[];
  ipv6_exclusions: string[];
  ipv4_prefixes: number[];
  ipv6_prefixes: number[];
};
type Policy = {
  l2vni_ranges: any[];
  l2vni_exclusions: any[];
  l3vni_ranges: any[];
  l3vni_exclusions: any[];
  vrfs: VRFPool[];
};
type Pool = Policy & {
  vlan_policy?: any;
  can_manage?: boolean;
  fabric_id: string;
  fabric_name: string;
  scope_id: string;
  can_reserve: boolean;
  roles?: string[];
};
type Snapshot = {
  ipam?: IpamSnapshot;
  revision: number;
  project_directory?: string | null;
  source_data?: string;
  pools: Pool[];
  reservations: any[];
  history?: any[];
  observed_segments: any[];
  coverage: { complete: boolean; issues: any[]; source_hash?: string };
  can_manage: boolean;
  address_spaces?: AddressSpace[];
};
type AddressSpace = Omit<
  VRFPool,
  "address_space_id" | "address_space_name" | "l3vni"
> & {
  members: {
    fabric_id: string;
    vrf_id: string;
    fabric_name?: string;
    vrf_name?: string;
    l3vni?: number | null;
  }[];
};
const emptyPolicy = (): Policy => ({
  l2vni_ranges: [],
  l2vni_exclusions: [],
  l3vni_ranges: [],
  l3vni_exclusions: [],
  vrfs: [],
});
const newVRF = (name = ""): VRFPool => ({
  id: name,
  name,
  ipv4_ranges: [],
  ipv4_exclusions: [],
  ipv6_ranges: [],
  ipv6_exclusions: [],
  ipv4_prefixes: [24, 25, 26, 27, 28],
  ipv6_prefixes: [64],
});
const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const statusText: Record<string, string> = {
  reserved: "予約済み",
  planned: "計画使用中",
  bound: "計画使用中",
  inflight: "投入中",
  used: "使用中",
  observed: "設定確認済み",
  released: "解除済み",
  applying: "投入中",
  partial: "部分投入",
  conflict: "競合",
  unknown: "要確認",
};
const status = (v: string) => statusText[v] || v;
const jst = (v?: string) => {
  if (!v) return "未取得";
  const d = new Date(v);
  return Number.isNaN(d.getTime())
    ? v
    : new Intl.DateTimeFormat("sv-SE", {
        timeZone: "Asia/Tokyo",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
        .format(d)
        .replace(" ", "T");
};
const policyOf = (pool?: Pool): Policy =>
  pool
    ? (Object.fromEntries(
        Object.keys(emptyPolicy()).map((k) => [
          k,
          copy((pool as any)[k] || []),
        ]),
      ) as Policy)
    : emptyPolicy();
const settingsPayload = (policy: Policy) => ({
  ...policy,
  vrfs: policy.vrfs.map(
    ({ address_space_id, address_space_name: _name, l3vni: _l3, ...v }) =>
      address_space_id
        ? {
            ...v,
            ipv4_ranges: [],
            ipv4_exclusions: [],
            ipv4_prefixes: [],
            ipv6_ranges: [],
            ipv6_exclusions: [],
            ipv6_prefixes: [],
          }
        : v,
  ),
});
const numericText = (value: any) =>
  typeof value === "number" || typeof value === "string"
    ? String(value)
    : Array.isArray(value)
      ? value.join("-")
      : value.start === value.end
        ? String(value.start)
        : `${value.start}-${value.end}`;
const words = (value: string) => value.split(/[\s,]+/).filter(Boolean);
function numericRanges(value: string) {
  return words(value).map((s) => {
    const match = /^(\d+)(?:-(\d+))?$/.exec(s);
    if (!match)
      throw Error(
        `番号範囲「${s}」は開始-終了、または番号一つで指定してください。`,
      );
    return match[2]
      ? `${Number(match[1])}-${Number(match[2])}`
      : String(Number(match[1]));
  });
}
function normalizeSegment(s: any, l3vni: number | null = null) {
  return {
    ...s,
    l3vni: s.l3vni ?? l3vni,
    ipv4_subnet: s.ipv4?.subnet || s.ipv4_subnet || "",
    ipv4_gateway: s.ipv4?.gateway || s.ipv4_gateway || "",
    ipv6_subnet: s.ipv6?.subnet || s.ipv6_subnet || "",
    ipv6_gateway: s.ipv6?.gateway || s.ipv6_gateway || "",
  };
}
function normalizeSnapshot(value: any): Snapshot {
  return {
    ...value,
    pools: value.pools.map((p: any) => ({ ...emptyPolicy(), ...p })),
    reservations: value.reservations.map((r: any) => ({
      ...r,
      owner: r.actor_name || r.actor,
      operation_id: r.operation_ref,
      segments: r.segments.map((s: any) => normalizeSegment(s, r.l3vni)),
    })),
  };
}
function sharedLabel(data: Snapshot, fabric: string, vrf: string) {
  const pool = data.pools
    .find((p) => p.fabric_id === fabric)
    ?.vrfs.find((v) => v.id === vrf);
  return pool?.address_space_name || pool?.address_space_id || "";
}
function useSnapshot(
  project: string,
  scope: string,
  request: Request,
  tick = 0,
  withAddresses = false,
) {
  const [data, setData] = useState<Snapshot | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    if (!project || !scope) return;
    setBusy(true);
    const resource = withAddresses ? "/ipam?include_allocation=true&compact=true&" : "?";
    request(
      `projects/${project}/allocations${resource}scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (!live) return;
        if (withAddresses) {
          const { allocation, ...ipam } = v;
          setData({ ...normalizeSnapshot(allocation), ipam });
        } else setData(normalizeSnapshot(v));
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
  }, [project, scope, tick, withAddresses]);
  return { data, error, busy };
}
function Coverage({ value }: { value: Snapshot["coverage"] }) {
  if (value.complete)
    return (
      <p className="alred-table-help">
        公開台帳と保存済み Config
        の照合結果です。機器への接続は行いません。取得後の外部変更を保証するものではありません。
      </p>
    );
  return (
    <Alert
      isInline
      variant="warning"
      title="空き状況が未確認のため、自動予約はできません"
    >
      <ul>
        {(value.issues || []).map((issue, i) => (
          <li key={i}>
            {typeof issue === "string"
              ? issue
              : issue.message || issue.code || "照合情報が不足しています。"}
          </li>
        ))}
      </ul>
      <p>
        対象範囲の Config
        を収集して、保存状態・公開台帳を確認後に再取得してください。未収集を空きとは扱いません。
      </p>
    </Alert>
  );
}
const shell = (value: string | number) =>
  "'" + String(value).replaceAll("'", "'\"'\"'") + "'";
function allocationCLI(directory: string, args: string, payload?: object) {
  if (!payload)
    return `cd ${shell(directory)} &&\nalred project allocations ${args} --project-dir .`;
  return `(\n  cd ${shell(directory)} || exit\n  allocation_input=$(mktemp) || exit\n  trap 'rm -f "$allocation_input"' EXIT\n  cat > "$allocation_input" <<'ALRED_ALLOCATION_JSON'\n${JSON.stringify(payload, null, 2)}\nALRED_ALLOCATION_JSON\n  alred project allocations ${args} --project-dir .\n)`;
}
function EquivalentCLI({ code }: { code: string }) {
  const [open, setOpen] = useState(false);
  return (
    <section>
      <Button variant="link" onClick={() => setOpen((v) => !v)}>
        同等の CLI
      </Button>
      {open && (
        <>
          <p>
            Project のファイル権限を持つ OS 利用者向けです。CLI の実施者は Web
            アカウントとは別に記録されます。revision
            が変わった場合は再確認してください。
          </p>
          <CliCode code={code} label="割当操作の同等 CLI" />
        </>
      )}
    </section>
  );
}
function RangeRows({
  label,
  values,
  change,
  numeric = false,
}: {
  label: string;
  values: any[];
  change: (v: any[]) => void;
  numeric?: boolean;
}) {
  return (
    <fieldset className="allocation-range">
      <legend>{label}</legend>
      {values.map((v, i) => (
        <div className="allocation-range-row" key={i}>
          <TextInput
            aria-label={`${label} ${i + 1}`}
            value={numeric ? numericText(v) : v}
            onChange={(_, next) =>
              change(values.map((row, j) => (i === j ? next : row)))
            }
          />
          <Button
            variant="link"
            aria-label={`${label} ${i + 1} を削除`}
            onClick={() => change(values.filter((_, j) => i !== j))}
          >
            削除
          </Button>
        </div>
      ))}
      <Button variant="secondary" onClick={() => change([...values, ""])}>
        {label} を追加
      </Button>
    </fieldset>
  );
}
export function AllocationPoolEditor({
  project,
  scope,
  pool,
  revision,
  request,
  initialVRF,
  directory,
  onSaved,
  onCancel,
  onShared,
}: {
  project: string;
  scope: string;
  pool: Pool;
  revision: number;
  request: Request;
  initialVRF?: string;
  directory?: string | null;
  onSaved: () => void;
  onCancel: () => void;
  onShared?: () => void;
}) {
  const [draft, setDraft] = useState<Policy>(() => {
    const value = policyOf(pool);
    if (initialVRF && !value.vrfs.some((v) => v.name === initialVRF))
      value.vrfs.push(newVRF(initialVRF));
    return value;
  });
  const [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [checked, setChecked] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [yamlDirty, setYamlDirty] = useState(false),
    [preview, setPreview] = useState<Policy | null>(null);
  const update = (patch: Partial<Policy>) => {
    setDraft({ ...draft, ...patch });
    setPreview(null);
    setChecked(false);
    setError("");
  };
  const setVRF = (index: number, patch: Partial<VRFPool>) =>
    update({
      vrfs: draft.vrfs.map((v, i) => (i === index ? { ...v, ...patch } : v)),
    });
  function confirm() {
    try {
      const value = copy(draft);
      for (const key of [
        "l2vni_ranges",
        "l2vni_exclusions",
        "l3vni_ranges",
        "l3vni_exclusions",
      ] as const)
        value[key] = numericRanges(value[key].map(numericText).join(" "));
      value.vrfs = value.vrfs.map((v) => ({
        ...v,
        id: v.id || v.name,
        ipv4_ranges: words(v.ipv4_ranges.join(" ")),
        ipv6_ranges: words(v.ipv6_ranges.join(" ")),
      }));
      setPreview(value);
      setChecked(false);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function save() {
    if (!preview || !checked) return;
    setBusy(true);
    setError("");
    try {
      await request(
        `projects/${project}/allocations/${initialVRF ? "vrf-settings" : "settings"}`,
        {
          scope_id: scope,
          fabric_id: pool.fabric_id,
          settings: initialVRF
            ? settingsPayload(preview).vrfs.find(
                (v: VRFPool) => v.name === initialVRF,
              )
            : settingsPayload(preview),
          expected_revision: revision,
          reason,
          current_password: password,
        },
      );
      onSaved();
    } catch (e) {
      setError((e as Error).message);
      setPreview(null);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  const groups = [
    ["l2vni", "L2VNI"],
    ["l3vni", "L3VNI"],
  ] as const;
  return (
    <section className="allocation-editor" aria-label="割当プールの編集">
      <Title headingLevel="h2">
        {pool.fabric_name || pool.fabric_id} の
        {initialVRF ? `${initialVRF} IP プール` : "VNI・IP 割当プール"}
      </Title>
      <p>
        設定は admin が管理します。レンジの保存だけでは VRF・L3VNI・SVI・Gateway
        の機器設定は生成しません。
      </p>
      {initialVRF ? (
        <p>この VRF の IP 範囲・除外・許可 Prefix だけを更新します。</p>
      ) : (
        <p>VLAN は選択した機器範囲、VNI は Project 全体で重複を確認します。</p>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      <AllocationYaml
        key={`${project}:${scope}:${pool.fabric_id}:${initialVRF || "all"}`}
        label="割当プール"
        value={
          initialVRF
            ? settingsPayload(draft).vrfs.find((v) => v.name === initialVRF)
            : settingsPayload(draft)
        }
        project={project}
        scope={scope}
        fabric={pool.fabric_id}
        kind={initialVRF ? "vrf-pool" : "allocation-pools"}
        request={request}
        disabled={busy}
        onDirty={(v) => {
          setYamlDirty(v);
          setPreview(null);
          setChecked(false);
        }}
        onChange={(v) => {
          if (
            initialVRF &&
            (v.name !== initialVRF ||
              v.id !== draft.vrfs.find((x) => x.name === initialVRF)?.id)
          )
            throw Error("この画面では対象 VRF の名前・ID は変更できません。");
          const incoming = initialVRF ? [v] : v.vrfs;
          const restoreShared = (entry: VRFPool) => {
            const shared = draft.vrfs.find(
              (x) => x.id === entry.id && x.address_space_id,
            );
            if (!shared) return entry;
            if (
              entry.name !== shared.name ||
              ([4, 6] as const).some((af) =>
                (["ranges", "exclusions", "prefixes"] as const).some(
                  (key) => (entry as any)[`ipv${af}_${key}`]?.length,
                ),
              )
            )
              throw Error(
                "共有 IP プールはこの YAML から変更できません。共有アドレス空間の画面を使用してください。",
              );
            return { ...entry, ...shared };
          };
          for (const shared of draft.vrfs.filter(
            (x) => x.address_space_id && (!initialVRF || x.name === initialVRF),
          ))
            if (!incoming.some((x: VRFPool) => x.id === shared.id))
              throw Error("共有 IP プールをこの画面から削除できません。");
          if (initialVRF)
            update({
              vrfs: draft.vrfs.map((x) =>
                x.name === initialVRF ? restoreShared(v) : x,
              ),
            });
          else update({ ...policyOf(v), vrfs: v.vrfs.map(restoreShared) });
        }}
      />
      <fieldset disabled={busy || yamlDirty}>
        <legend>複数レンジと除外</legend>
        <div className="allocation-grid">
          {!initialVRF &&
            groups.map(([key, label]) => (
              <section key={key}>
                <RangeRows
                  label={`${label} 範囲`}
                  numeric
                  values={draft[`${key}_ranges`]}
                  change={(v) => update({ [`${key}_ranges`]: v })}
                />
                <label>
                  {label} 除外番号・範囲
                  <TextInput
                    aria-label={`${label} 除外番号・範囲`}
                    value={draft[`${key}_exclusions`]
                      .map(numericText)
                      .join(", ")}
                    onChange={(_, v) =>
                      update({ [`${key}_exclusions`]: words(v) })
                    }
                  />
                </label>
              </section>
            ))}
        </div>
        {!initialVRF && (
          <p>
            番号は 101-199
            の形式。除外はカンマ区切りで複数指定できます。全範囲の若番号から割り当てます。
          </p>
        )}
        {!initialVRF && (
          <p>
            VLAN の範囲・除外・利用権限は「VLAN プール・割当方針」で設定します。
          </p>
        )}
        {draft.vrfs.map(
          (v, i) =>
            (!initialVRF || v.name === initialVRF) && (
              <fieldset key={i}>
                <legend>VRF の IP 割当プール {i + 1}</legend>
                <label>
                  VRF 名
                  <TextInput
                    aria-label={`プール VRF 名 ${i + 1}`}
                    value={v.name}
                    isDisabled={!!v.address_space_id || !!initialVRF}
                    onChange={(_, name) => setVRF(i, { name, id: name })}
                  />
                </label>
                <p>
                  VRF 識別子は名前と一致させます。名前の変更は別 VRF
                  として検証され、使用中・予約済みの VRF は削除できません。
                </p>
                {v.address_space_id && (
                  <Alert
                    isInline
                    variant="info"
                    title={`共有アドレス空間：${v.address_space_name || v.address_space_id}`}
                  >
                    <p>
                      IP 範囲・除外・Prefix は共有設定で管理します。この Fabric
                      からは変更できません。
                    </p>
                    {onShared ? (
                      <Button variant="link" onClick={onShared}>
                        共有アドレス空間の設定へ
                      </Button>
                    ) : (
                      <p>
                        IAM と管理 → IP・VNI・VLAN 管理 →
                        共有アドレス空間で変更できます。
                      </p>
                    )}
                  </Alert>
                )}
                <fieldset
                  disabled={!!v.address_space_id}
                  className="allocation-grid"
                >
                  {([4, 6] as const).map((af) => {
                    const ranges = `ipv${af}_ranges` as const,
                      exclusions = `ipv${af}_exclusions` as const,
                      prefixes = `ipv${af}_prefixes` as const;
                    return (
                      <section key={af}>
                        <RangeRows
                          label={`VRF ${i + 1} IPv${af} CIDR`}
                          values={v[ranges]}
                          change={(next) => setVRF(i, { [ranges]: next })}
                        />
                        <label>
                          IPv{af} 除外 CIDR
                          <TextInput
                            aria-label={`VRF ${i + 1} IPv${af} 除外 CIDR`}
                            value={v[exclusions].join(", ")}
                            onChange={(_, next) =>
                              setVRF(i, { [exclusions]: words(next) })
                            }
                          />
                        </label>
                        <label>
                          許可 Prefix
                          <TextInput
                            aria-label={`VRF ${i + 1} IPv${af} 許可 Prefix`}
                            value={v[prefixes].join(", ")}
                            onChange={(_, next) =>
                              setVRF(i, {
                                [prefixes]: words(next).map((n) =>
                                  Number(n.replace(/^\//, "")),
                                ),
                              })
                            }
                          />
                        </label>
                      </section>
                    );
                  })}
                </fieldset>
                <Button
                  variant="link"
                  isDisabled={!!v.address_space_id || !!initialVRF}
                  onClick={() =>
                    update({ vrfs: draft.vrfs.filter((_, n) => n !== i) })
                  }
                >
                  VRF プール {i + 1} を削除
                </Button>
              </fieldset>
            ),
        )}
        {!initialVRF && (
          <Button
            variant="secondary"
            onClick={() => update({ vrfs: [...draft.vrfs, newVRF()] })}
          >
            VRF の IP プールを追加
          </Button>
        )}
        <FormGroup label="設定変更理由" fieldId="allocation-policy-reason">
          <TextInput
            id="allocation-policy-reason"
            value={reason}
            onChange={(_, v) => {
              setReason(v);
              setChecked(false);
            }}
            maxLength={500}
          />
        </FormGroup>
        <Button variant="primary" isDisabled={!reason.trim()} onClick={confirm}>
          変更内容を確認
        </Button>
        {preview && (
          <section aria-label="割当プール設定の確認">
            <h3>設定変更の確認</h3>
            <p>
              使用中・予約済みリソースを外す縮小や重複は、保存時に拒否します。設定変更後は以前の候補を使えません。
            </p>
            <div className="allocation-grid">
              <details>
                <summary>変更前</summary>
                <pre>
                  {JSON.stringify(
                    initialVRF
                      ? policyOf(pool).vrfs.find((v) => v.name === initialVRF)
                      : policyOf(pool),
                    null,
                    2,
                  )}
                </pre>
              </details>
              <details open>
                <summary>変更後</summary>
                <pre>
                  {JSON.stringify(
                    initialVRF
                      ? preview.vrfs.find((v) => v.name === initialVRF)
                      : preview,
                    null,
                    2,
                  )}
                </pre>
              </details>
            </div>
            <Checkbox
              id="allocation-policy-ack"
              label="対象 Fabric と変更内容を確認しました"
              isChecked={checked}
              onChange={(_, v) => setChecked(v)}
            />
            <FormGroup
              label="自分の現在のパスワード"
              fieldId="allocation-policy-password"
            >
              <TextInput
                id="allocation-policy-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(_, v) => setPassword(v)}
              />
            </FormGroup>
            <Button
              isDisabled={!checked || !password || !reason.trim()}
              onClick={() => void save()}
            >
              割当プールを保存
            </Button>
            {directory && (
              <EquivalentCLI
                code={allocationCLI(
                  directory,
                  `${initialVRF ? "vrf-settings" : "settings"} --fabric-id ${shell(pool.fabric_id)} --file "$allocation_input" --expected-revision ${revision} --reason ${shell(reason)}`,
                  initialVRF
                    ? settingsPayload(preview).vrfs.find(
                        (v: VRFPool) => v.name === initialVRF,
                      )
                    : settingsPayload(preview),
                )}
              />
            )}
          </section>
        )}
        <Button variant="link" onClick={onCancel}>
          編集を閉じる
        </Button>
      </fieldset>
    </section>
  );
}

function RemovalCoverage({ path, request, checked }: {
  path: string; request: Request; checked: (hash: string, blocked: boolean) => void;
}) {
  const [coverage, setCoverage] = useState<Record<string, {total: number; hosts: string[]}> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function review() {
    setBusy(true);
    setCoverage(null);
    checked("", true);
    setError("");
    try {
      const result = await request(path);
      setCoverage(result.coverage);
      setError(result.transfer_blocker || "");
      checked(result.can_transfer ? result.confirmation_hash : "",
        result.coverage.unverified.total > 0 || (result.coverage.require_hold.total > 0 && !result.can_transfer));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <section aria-label="撤去後の Config 確認範囲">
    <Button variant="secondary" isDisabled={busy} onClick={review}>
      {busy ? "照合中" : "返却範囲を確認"}
    </Button>
    {error && <Alert isInline variant="danger" title={error} />}
    {coverage && <div aria-live="polite">
      <table className="alred-data-table"><thead><tr>
        <th>撤去後の Config</th><th>Project 全体</th><th>選択範囲の機器</th>
      </tr></thead><tbody>
        {Object.entries({fresh: "確認済み", require_hold: "停止中・保護が必要", unverified: "未確認"}).map(([key, name]) =>
          <tr key={key}><th>{name}</th><td>{coverage[key].total} 台</td><td>{coverage[key].hosts.join("、") || "—"}</td></tr>
        )}
      </tbody></table>
      {(coverage.require_hold.total > 0 || coverage.unverified.total > 0) &&
        <p>予約を保持しています。通常の解放には Project 全台の撤去後 Config が必要です。</p>}
    </div>}
  </section>;
}

function ReconcileProtection({devices, base, scope, revision, request, reload}: {
  devices: {id: string; name: string}[]; base: string; scope: string; revision: number; request: Request; reload: () => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const requestId = useRef(crypto.randomUUID());
  async function reconcile() {
    setBusy(true);
    setError("");
    try {
      await request(base + "/reconcile-protection", {scope_id: scope, expected_revision: revision,
        request_id: requestId.current, devices: selected, reason});
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <details><summary>復帰機器の保護を解除</summary>
    {devices.map(d => <Checkbox key={d.id} id={`recover-${base.split("/").pop()}-${d.id}`} label={d.name}
      isChecked={selected.includes(d.id)} isDisabled={busy}
      onChange={(_, on) => setSelected(on ? [...selected, d.id] : selected.filter(id => id !== d.id))} />)}
    <label>保護解除理由<TextInput value={reason} onChange={(_, v) => setReason(v)} maxLength={500} /></label>
    {error && <Alert isInline variant="danger" title={error} />}
    <Button variant="secondary" isDisabled={busy || !reason.trim() || !selected.length} onClick={reconcile}>
      復帰後の Config を照合して保護を解除
    </Button>
  </details>;
}

function ReservationList({
  data,
  project,
  scope,
  request,
  reload,
}: {
  data: Snapshot;
  project: string;
  scope: string;
  request: Request;
  reload: () => void;
}) {
  const [cancelPlan, setCancelPlan] = useState(false);
  const [cancelCreation, setCancelCreation] = useState(false);
  const [selection, setSelection] = useState<any>(null),
    [reason, setReason] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [coverageReview, setCoverageReview] = useState({key:"", hash:"", blocked:false});
  const key = JSON.stringify([project, scope, selection?.id, data.revision, cancelCreation]);
  const transferHash = coverageReview.key === key ? coverageReview.hash : "";
  const requestId = useRef(crypto.randomUUID());
  const creationLayer = selection?.can_cancel_restored_l3 ? "L3" : "L2";
  async function release() {
    setBusy(true);
    setError("");
    try {
      if (transferHash) {
        await request(`projects/${project}/allocations/${selection.id}/protect-removal`, {
          scope_id:scope, expected_revision:data.revision, reason, request_id:requestId.current,
          confirmation_hash:transferHash,
        });
      } else await request(`projects/${project}/allocations/${selection.id}/release`, {
        scope_id: scope,
        expected_revision: data.revision,
        reason,
        ...(cancelCreation
          ? { [selection.can_cancel_restored_l3 ? "cancel_restored_l3" : "cancel_restored_l2"]: cancelPlan }
          : selection.can_release_removed
          ? { confirm_verified_removal: cancelPlan }
          : {}),
        ...(selection.can_cancel_plan
          ? { confirm_plan_cancel: cancelPlan }
          : {}),
      });
      setSelection(null);
      setReason("");
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="予約・割当一覧">
      <Title headingLevel="h2">予約・割当一覧</Title>
      <p>
        admin、または現在も編集権限を持つ予約者本人が未投入の予約を解除できます。計画使用中・投入中・使用中は単純解除できません。解除は機器設定の削除ではありません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <div
        className="alred-table-scroll"
        role="region"
        aria-label="予約一覧"
        tabIndex={0}
      >
        <table className="alred-data-table">
          <thead>
            <tr>
              {[
                "予約 ID",
                "Fabric / VRF",
                "VLAN / VNI / アドレス",
                "予約者・理由",
                "状態・日時（JST / UTC+9）",
                "操作",
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.reservations.map((r) => (
              <tr key={r.id}>
                <td>
                  {r.id}
                  <br />
                  {r.operation_id || ""}
                </td>
                <td>
                  {r.fabric_name || r.request.fabric_id}
                  <br />
                  {r.request.vrf_id || "L2 のみ"}
                  <p>
                    VLAN 範囲：{r.vlan_pool?.name || "Fabric 既定"} /{" "}
                    {r.vlan_scope?.type || "fabric"}
                  </p>
                  {!!r.vlan_scope?.members?.length && (
                    <details>
                      <summary>予約範囲の機器</summary>
                      {r.vlan_scope.members.join(", ")}
                    </details>
                  )}
                  {r.address_space_id && (
                    <p>
                      共有：
                      {sharedLabel(
                        data,
                        r.request.fabric_id,
                        r.request.vrf_id,
                      ) || r.address_space_id}
                    </p>
                  )}
                </td>
                <td>
                  {r.segments.map((s: any, i: number) => (
                    <div key={i}>
                      VLAN{" "}
                      {s.vlan ??
                        Object.entries(s.vlan_assignments || {})
                          .map(([h, v]) => `${h}: ${v}`)
                          .join(", ")}{" "}
                      / L2VNI {s.l2vni} / L3VNI {s.l3vni || "新規なし"}
                      <br />
                      {s.ipv4_subnet || ""} {s.ipv6_subnet || ""}
                    </div>
                  ))}
                </td>
                <td>
                  {r.owner}
                  <br />
                  {r.reason}
                </td>
                <td>
                  {status(r.state)}
                  <br />
                  予約：{jst(r.created_at)}
                  {r.protected_device_count > 0 && <p>停止機器 {r.protected_device_count} 台を保護中</p>}
                  {r.protected_devices?.length > 0 && <ReconcileProtection
                    key={JSON.stringify([scope, r.id, data.revision])} devices={r.protected_devices}
                    base={`projects/${project}/allocations/${r.id}`} scope={scope} revision={data.revision}
                    request={request} reload={reload} />}
                  {r.released_at && (
                    <>
                      <br />
                      解除：{jst(r.released_at)}
                    </>
                  )}
                </td>
                <td>
                  <Button
                    variant="secondary"
                    isDisabled={
                      (!r.can_release &&
                        !r.can_cancel_plan &&
                        !r.can_release_removed) ||
                      busy
                    }
                    onClick={() => {
                      setCoverageReview({key:"", hash:"", blocked:false});
                      requestId.current = crypto.randomUUID();
                      setSelection(r);
                      setReason("");
                      setCancelPlan(false);
                      setCancelCreation(false);
                    }}
                  >
                    {r.can_release_removed ? "撤去確認後の解放" : "予約解除"}
                  </Button>
                  {(r.can_cancel_restored_l2 || r.can_cancel_restored_l3) && (
                    <Button variant="secondary" isDisabled={busy} onClick={() => {
                      setCoverageReview({key:"", hash:"", blocked:false});
                      requestId.current = crypto.randomUUID();
                      setSelection(r);
                      setReason("");
                      setCancelPlan(false);
                      setCancelCreation(true);
                    }}>
                      切り戻した {r.can_cancel_restored_l3 ? "VRF／L3VNI" : "L2"} の管理を取り消す
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!data.reservations.length && <p>この範囲に予約はありません。</p>}
      {selection && (
        <section aria-label="予約解除の確認">
          <h3>{cancelCreation ? `切り戻した ${creationLayer} の管理取消` : "予約解除"}（{selection.id}）</h3>
          <p>
            {cancelCreation
              ? selection.can_cancel_restored_l3
                ? `VRF ${selection.vrf_name}／L3VNI ${selection.l3vni}${selection.transit_vlan ? `／transit VLAN ${selection.transit_vlan}` : ""} の希望配置と割当を取り消します。設定対象は ${selection.request.targets.join("、")} です。`
                : `L2VNI ${selection.segments[0].l2vni} の希望配置を新しい revision で取り消し、VLAN・VNI と関連するアドレスの割当を解放します。設定対象は ${selection.request.targets.join("、")} です。`
              : "この予約のセグメント一式を解除します。解除後は予約値を計画へ使用できません。"}
          </p>
          {selection.can_release_removed && !cancelCreation && <RemovalCoverage
            key={key} checked={(hash, blocked) => { setCoverageReview({key, hash, blocked}); setCancelPlan(false); }}
            path={`projects/${project}/allocations/${selection.id}/removal-coverage?scope_id=${encodeURIComponent(scope)}&expected_revision=${data.revision}`}
            request={request}
          />}
          <FormGroup label="解除理由" fieldId="allocation-release-reason">
            <TextInput
              id="allocation-release-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
              maxLength={500}
            />
          </FormGroup>
          {selection.can_cancel_plan && (
            <Checkbox
              id="allocation-cancel-plan"
              label="関連する未投入計画を無効化してから予約を解除します"
              isChecked={cancelPlan}
              onChange={(_, v) => setCancelPlan(v)}
            />
          )}
          {selection.can_release_removed && (
            <Checkbox
              id="allocation-release-removed"
              label={transferHash ? "停止中の機器への再割当を保護し、元の予約を返却します" : cancelCreation
                ? "全対象の切り戻しを確認し、この希望配置と割当を取り消します"
                : "撤去作業の構成照合と最新の保存済み Config を検査し、予約一式が未使用の場合だけ解放します"}
              isChecked={cancelPlan}
              onChange={(_, v) => setCancelPlan(v)}
            />
          )}
          <Button
            variant="danger"
            isDisabled={
              !reason.trim() ||
              (coverageReview.key === key && coverageReview.blocked) || busy ||
              ((selection.can_cancel_plan || selection.can_release_removed) &&
                !cancelPlan)
            }
            onClick={() => void release()}
          >
            {transferHash ? "停止機器を保護して返却を確定" : cancelCreation ? "希望配置の取消と割当解放を確定" : "予約解除を確定"}
          </Button>
          {data.project_directory && !selection.can_cancel_plan && !transferHash && (
            <EquivalentCLI
              code={allocationCLI(
                data.project_directory,
                `release --reservation-id ${shell(selection.id)} --expected-revision ${data.revision} --reason ${shell(reason)}${cancelCreation ? ` --cancel-restored-${creationLayer.toLowerCase()}` : selection.can_release_removed ? " --confirm-verified-removal" : ""}`,
              )}
            />
          )}
          {data.project_directory && selection.can_cancel_plan && (
            <>
              <p>
                CLI
                では先に計画を取り消します。実行後に割当情報を再取得し、更新された
                revision の予約解除コマンドを使用してください。
              </p>
              <EquivalentCLI
                code={allocationCLI(
                  data.project_directory,
                  `cancel-plan --reservation-id ${shell(selection.id)} --expected-revision ${data.revision} --reason ${shell(reason)}`,
                )}
              />
            </>
          )}
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => setSelection(null)}
          >
            戻る
          </Button>
        </section>
      )}
    </section>
  );
}

const contains = (parent: string, child: string) => {
  const p = cidrBound(parent),
    c = cidrBound(child);
  return !!p && !!c && p[2] === c[2] && p[0] <= c[0] && p[1] >= c[1];
};
function saveTable(rows: string[][], format: "csv" | "md") {
  const protect = (v: string) => (/^[=+@\-\t\r]/.test(v) ? "'" + v : v);
  const text =
    format === "csv"
      ? rows
          .map((r) =>
            r
              .map((v) => '"' + protect(v).replaceAll('"', '""') + '"')
              .join(","),
          )
          .join("\r\n")
      : [rows[0], rows[0].map(() => "---"), ...rows.slice(1)]
          .map(
            (r) =>
              "| " +
              r
                .map((v) => v.replaceAll("|", "\\|").replaceAll("\n", " "))
                .join(" | ") +
              " |",
          )
          .join("\n");
  const url = URL.createObjectURL(
    new Blob([text], { type: "text/plain;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = `ip-addresses.${format}`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function Addresses({ data }: { data: Snapshot }) {
  const [vrf, setVRF] = useState(""),
    [af, setAF] = useState(""),
    [state, setState] = useState(""),
    [view, setView] = useState("map"),
    [query, setQuery] = useState(""),
    [detail, setDetail] = useState<any>(null);
  const pools = data.pools.flatMap((p) =>
    p.vrfs.map((v) => ({
      ...v,
      fabric_id: p.fabric_id,
      fabric_name: p.fabric_name,
      key: `${p.fabric_id}/${v.id}`,
    })),
  );
  const records = [
    ...data.observed_segments.map((s) => ({
      ...s,
      id: s.id || `${s.fabric_id}/${s.vrf_id}/${s.subnet}`,
      [`${s.af === "IPv6" ? "ipv6" : "ipv4"}_subnet`]: s.subnet,
      [`${s.af === "IPv6" ? "ipv6" : "ipv4"}_gateway`]: s.gateway,
      targets: s.hosts,
      sources: s.source_record,
      state: s.status || "observed",
    })),
    ...data.reservations
      .filter((r) => r.state !== "released")
      .flatMap((r) =>
        r.segments.map((s: any, i: number) => ({
          ...s,
          id: `${r.id}:${i}`,
          fabric_id: r.request.fabric_id,
          vrf_id: r.request.vrf_id,
          vrf: r.vrf_name || r.request.vrf_id,
          state: r.state,
          owner: r.owner,
          reason: r.reason,
          created_at: r.created_at,
          targets: r.request.targets,
        })),
      ),
  ];
  for (const record of records) {
    const name = record.vrf_id || record.vrf || "default",
      key = `${record.fabric_id}/${name}`;
    if (!pools.some((p) => p.key === key))
      pools.push({
        ...newVRF(name),
        fabric_id: record.fabric_id,
        fabric_name:
          data.pools.find((p) => p.fabric_id === record.fabric_id)
            ?.fabric_name || record.fabric_id,
        key,
      });
  }
  const rawEntries = records.flatMap((s) =>
    [4, 6].flatMap((n) => {
      const subnet = s[`ipv${n}_subnet`];
      return subnet
        ? [
            {
              ...s,
              af: n,
              subnet,
              gateway: s[`ipv${n}_gateway`] || "未確認",
              key: `${s.fabric_id}/${s.vrf_id || s.vrf}`,
              record_id: s.id,
            },
          ]
        : [];
    }),
  );
  // An observed Anycast segment and its own reservation are one address entry.
  // Preserve a different observed Gateway as a distinct finding for review.
  const entriesByKey = new Map<string, any>();
  for (const entry of rawEntries) {
    const key = [
      entry.key,
      entry.subnet,
      entry.gateway,
      entry.vlan,
      entry.l2vni,
    ].join("/");
    const prior = entriesByKey.get(key);
    entriesByKey.set(
      key,
      prior
        ? {
            ...prior,
            ...entry,
            collected_at: prior.collected_at || entry.collected_at,
            sources: prior.sources || entry.sources,
            hosts_observed: prior.targets,
            observed: true,
          }
        : entry,
    );
  }
  const entries = [...entriesByKey.values()];
  const filtered = entries.filter(
    (e) =>
      (!vrf || e.key === vrf) &&
      (!af || String(e.af) === af) &&
      (!state || e.state === state) &&
      (!query ||
        [
          e.subnet,
          e.gateway,
          e.vrf,
          e.vrf_id,
          String(e.vlan),
          String(e.l2vni),
          ...(e.targets || []),
        ]
          .join(" ")
          .toLowerCase()
          .includes(query.toLowerCase())),
  );
  const columns = [
    "Fabric",
    "VRF",
    "共有アドレス空間",
    "AF",
    "サブネット",
    "Gateway",
    "VLAN",
    "L2VNI",
    "L3VNI",
    "状態",
    "取得日時（JST / UTC+9）",
  ];
  const cells = (e: any) => [
    data.pools.find((p) => p.fabric_id === e.fabric_id)?.fabric_name ||
      e.fabric_id,
    e.vrf || e.vrf_id || "未確認",
    sharedLabel(data, e.fabric_id, e.vrf_id),
    `IPv${e.af}`,
    e.subnet,
    e.gateway,
    String(e.vlan ?? ""),
    String(e.l2vni ?? ""),
    String(e.l3vni ?? ""),
    status(e.state),
    e.collected_at ? jst(e.collected_at) : "未取得（予約）",
  ];
  return (
    <section aria-label="IP アドレス管理">
      <Title headingLevel="h2">IP アドレス管理</Title>
      <p>
        VRF → CIDR → セグメントの順に範囲と割当を確認します。Anycast Gateway
        の機器別設定と論理セグメントを区別します。
      </p>
      <Coverage value={data.coverage} />
      <div className="alred-table-toolbar">
        <FormGroup label="VRF" fieldId="allocation-vrf-filter">
          <FormSelect
            id="allocation-vrf-filter"
            value={vrf}
            onChange={(_, v) => {
              setVRF(v);
              setDetail(null);
            }}
          >
            <FormSelectOption value="" label="すべて" />
            {pools.map((p) => (
              <FormSelectOption
                key={p.key}
                value={p.key}
                label={`${p.fabric_name} / ${p.name}`}
              />
            ))}
          </FormSelect>
        </FormGroup>
        <FormGroup label="AF" fieldId="allocation-af">
          <FormSelect
            id="allocation-af"
            value={af}
            onChange={(_, v) => setAF(v)}
          >
            <FormSelectOption value="" label="IPv4 / IPv6" />
            <FormSelectOption value="4" label="IPv4" />
            <FormSelectOption value="6" label="IPv6" />
          </FormSelect>
        </FormGroup>
        <FormGroup label="割当状態" fieldId="allocation-state">
          <FormSelect
            id="allocation-state"
            value={state}
            onChange={(_, v) => setState(v)}
          >
            <FormSelectOption value="" label="すべて" />
            {[
              "observed",
              "reserved",
              "bound",
              "inflight",
              "used",
              "unknown",
              "conflict",
            ].map((s) => (
              <FormSelectOption key={s} value={s} label={status(s)} />
            ))}
          </FormSelect>
        </FormGroup>
        <FormGroup label="表示" fieldId="allocation-view">
          <FormSelect
            id="allocation-view"
            value={view}
            onChange={(_, v) => setView(v)}
          >
            <FormSelectOption value="map" label="アドレスマップ" />
            <FormSelectOption value="table" label="セグメント一覧" />
          </FormSelect>
        </FormGroup>
        <FormGroup label="IP・VRF・機器を検索" fieldId="allocation-search">
          <TextInput
            id="allocation-search"
            value={query}
            onChange={(_, v) => setQuery(v)}
          />
        </FormGroup>
      </div>
      <p role="status">
        表示 {filtered.length} アドレス /{" "}
        {
          new Set(
            filtered.map(
              (e) => `${e.key}/${e.vlan ?? e.subnet}/${e.l2vni ?? ""}`,
            ),
          ).size
        }{" "}
        セグメント。IPv4／IPv6 は別のアドレス行です。
      </p>
      {view === "map" ? (
        <div className="allocation-grid">
          {pools
            .filter((p) => !vrf || p.key === vrf)
            .map((p) => (
              <Card key={p.key}>
                <CardBody>
                  <small>{p.fabric_name}</small>
                  <h3>{p.name}</h3>
                  {p.address_space_id && (
                    <p>
                      共有アドレス空間：
                      {p.address_space_name || p.address_space_id}
                      （表示は許可された Fabric の情報のみ）
                    </p>
                  )}
                  {([4, 6] as const)
                    .filter((n) => !af || String(n) === af)
                    .flatMap((n) =>
                      p[`ipv${n}_ranges`].map((cidr) => {
                        const rows = filtered.filter(
                          (e) =>
                            e.key === p.key &&
                            e.af === n &&
                            contains(cidr, e.subnet),
                        );
                        const exclusions = p[`ipv${n}_exclusions`].filter((c) =>
                          contains(cidr, c),
                        );
                        return (
                          <details
                            key={cidr}
                            className="allocation-cidr"
                            open={rows.length > 0}
                          >
                            <summary>
                              <strong>{cidr}</strong> · IPv{n} · {rows.length}{" "}
                              件
                            </summary>
                            <p>
                              除外：{exclusions.join(", ") || "なし"} /
                              {data.coverage.complete
                                ? "表示されない部分の空きは候補作成で確認してください。端末稼働は判定しません。"
                                : "空き状況は未確認です。表示がない部分を未使用とは扱いません。"}
                            </p>
                            <div className="allocation-segments">
                              {rows.map((e, i) => (
                                <Button
                                  key={i}
                                  variant="secondary"
                                  className="allocation-segment"
                                  onClick={() => setDetail(e)}
                                >
                                  <strong>{e.subnet}</strong>
                                  <span>
                                    {status(e.state)} · VLAN {e.vlan} · L2VNI{" "}
                                    {e.l2vni}
                                  </span>
                                </Button>
                              ))}
                            </div>
                            {!rows.length && (
                              <p>この条件の割当はありません。</p>
                            )}
                          </details>
                        );
                      }),
                    )}
                  {!p.ipv4_ranges.length && !p.ipv6_ranges.length && (
                    <p>
                      IP
                      レンジ未設定。観測済みセグメントは以下から確認できます。
                    </p>
                  )}
                  {filtered
                    .filter(
                      (e) =>
                        e.key === p.key &&
                        !p[`ipv${e.af === 6 ? 6 : 4}_ranges`].some((c) =>
                          contains(c, e.subnet),
                        ),
                    )
                    .map((e, i) => (
                      <div key={i}>
                        <Button variant="link" onClick={() => setDetail(e)}>
                          {e.subnet} · {status(e.state)} · 管理プール外
                        </Button>
                      </div>
                    ))}
                </CardBody>
              </Card>
            ))}
          {!pools.length && (
            <p>
              管理する IP
              プールは未設定です。保存済みの観測アドレスはセグメント一覧で確認できます。
            </p>
          )}
        </div>
      ) : (
        <div
          className="alred-table-scroll"
          role="region"
          aria-label="アドレス一覧"
          tabIndex={0}
        >
          <table className="alred-data-table">
            <thead>
              <tr>
                {columns.map((h) => (
                  <th key={h}>{h}</th>
                ))}
                <th>詳細</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((e, i) => (
                <tr key={i}>
                  {cells(e).map((v, n) => (
                    <td key={n}>{v}</td>
                  ))}
                  <td>
                    <Button variant="link" onClick={() => setDetail(e)}>
                      機器・根拠
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {detail && (
        <section aria-label="セグメント詳細" className="allocation-detail">
          <h3>
            {detail.vrf || detail.vrf_id} / {detail.subnet}
          </h3>
          <p>
            Gateway：{detail.gateway} / {status(detail.state)}。用途：
            {detail.reason || "未記載"}
          </p>
          <div className="alred-table-scroll">
            <table className="alred-data-table">
              <thead>
                <tr>
                  <th>対象機器</th>
                  <th>Interface</th>
                  <th>Gateway</th>
                  <th>取得日時（JST / UTC+9）</th>
                </tr>
              </thead>
              <tbody>
                {(detail.targets || []).map((h: string) => (
                  <tr key={h}>
                    <td>{h}</td>
                    <td>
                      {detail.evidence?.find((e: any) => e.hostname === h)
                        ?.interface ||
                        detail.interface ||
                        (detail.vlan
                          ? `Vlan${detail.vlan}`
                          : (detail.interfaces || []).join(", ") || "未確認")}
                    </td>
                    <td>{detail.gateway}</td>
                    <td>
                      {detail.collected_at
                        ? jst(
                            detail.evidence?.find((e: any) => e.hostname === h)
                              ?.collected_at || detail.collected_at,
                          )
                        : "未取得（予約）"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {detail.created_at && (
            <p>
              予約日時（JST / UTC+9）：{jst(detail.created_at)} / 予約者：
              {detail.owner}
            </p>
          )}
          <details>
            <summary>表示ソースデータ</summary>
            <pre>
              {JSON.stringify(
                detail.evidence ||
                  detail.sources || {
                    source_hash: data.coverage.source_hash,
                    reservation_id: detail.record_id,
                  },
                null,
                2,
              )}
            </pre>
          </details>
          <Button variant="link" onClick={() => setDetail(null)}>
            詳細を閉じる
          </Button>
        </section>
      )}
      <div className="allocation-actions">
        <Button
          variant="secondary"
          onClick={() => saveTable([columns, ...filtered.map(cells)], "csv")}
        >
          絞り込んだ一覧を CSV 取得
        </Button>
        <Button
          variant="secondary"
          onClick={() => saveTable([columns, ...filtered.map(cells)], "md")}
        >
          絞り込んだ一覧を Markdown 取得
        </Button>
      </div>
    </section>
  );
}

function SharedAddressSpaces({
  initial,
  data,
  project,
  scope,
  request,
  reload,
}: {
  initial?: AddressSpace["members"];
  data: Snapshot;
  project: string;
  scope: string;
  request: Request;
  reload: () => void;
}) {
  const [editing, setEditing] = useState<AddressSpace | null>(
      initial ? { ...newVRF(), members: initial } : null,
    ),
    [existing, setExisting] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [preview, setPreview] = useState(false),
    [checked, setChecked] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const members = data.pools.flatMap((p) =>
    p.vrfs.map((v) => ({
      ...v,
      fabric_id: p.fabric_id,
      fabric_name: p.fabric_name,
      key: `${p.fabric_id}/${v.id}`,
    })),
  );
  const change = (patch: Partial<AddressSpace>) => {
    setEditing((v) => (v ? { ...v, ...patch } : v));
    setPreview(false);
    setChecked(false);
    setError("");
  };
  const open = (value?: AddressSpace) => {
    setEditing(value ? copy(value) : { ...newVRF(), members: [] });
    setExisting(!!value);
    setReason("");
    setPassword("");
    setPreview(false);
    setChecked(false);
    setError("");
    setNotice("");
  };
  const settings = editing && {
    name: editing.name,
    members: editing.members.map((m) => ({
      fabric_id: m.fabric_id,
      vrf_id: m.vrf_id,
    })),
    ...Object.fromEntries(
      ([4, 6] as const).flatMap((af) => [
        [`ipv${af}_ranges`, editing[`ipv${af}_ranges`]],
        [`ipv${af}_exclusions`, editing[`ipv${af}_exclusions`]],
        [`ipv${af}_prefixes`, editing[`ipv${af}_prefixes`]],
      ]),
    ),
  };
  async function save() {
    if (!editing || !settings || !checked) return;
    setBusy(true);
    setError("");
    try {
      await request(`projects/${project}/allocations/address-spaces`, {
        scope_id: scope,
        space_id: editing.id,
        settings,
        expected_revision: data.revision,
        reason,
        current_password: password,
      });
      setEditing(null);
      setNotice(
        "共有アドレス空間を保存しました。以前の未確定候補は使用できません。",
      );
      reload();
    } catch (e) {
      setError((e as Error).message);
      setPreview(false);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <section aria-label="共有アドレス空間の管理">
      <Title headingLevel="h2">共有アドレス空間</Title>
      <p>
        接続された同一テナントの VRF を管理者が関連付け、IP の重複を Fabric
        間で防ぎます。同じ L3VNI でも自動統合しません。DSVNI により L3VNI
        が異なる VRF も登録できます。
      </p>
      <p>
        DCI の疎通保証・BGW の設定変更は行いません。ローカルの VRF 名・L3VNI
        と対象 Fabric の操作権限を維持します。複数 Fabric
        を関連付ける場合は、ヘッダーの基盤・機器範囲を「すべて」にしてください。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      {!editing ? (
        <>
          <Button onClick={() => open()}>共有アドレス空間を作成</Button>
          <div className="allocation-grid">
            {(data.address_spaces || []).map((space) => (
              <Card key={space.id}>
                <CardBody>
                  <h3>{space.name}</h3>
                  <p>ID：{space.id}</p>
                  <div className="alred-table-scroll">
                    <table className="alred-data-table">
                      <thead>
                        <tr>
                          <th>Fabric</th>
                          <th>VRF</th>
                          <th>保存済み L3VNI</th>
                        </tr>
                      </thead>
                      <tbody>
                        {space.members.map((m) => (
                          <tr key={`${m.fabric_id}/${m.vrf_id}`}>
                            <td>{m.fabric_name || m.fabric_id}</td>
                            <td>{m.vrf_name || m.vrf_id}</td>
                            <td>{m.l3vni ?? "未確認"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p>IPv4：{space.ipv4_ranges.join(", ") || "未設定"}</p>
                  <p>IPv6：{space.ipv6_ranges.join(", ") || "未設定"}</p>
                  <Button onClick={() => open(space)}>共有プールを編集</Button>
                </CardBody>
              </Card>
            ))}
          </div>
          {!data.address_spaces?.length && (
            <p>
              現在の表示範囲で管理できる共有アドレス空間はありません。登録済みの共有設定を確認する場合は、基盤・機器範囲の「すべて」も確認してください。関連付けない
              VRF は Fabric ごとに独立したままです。
            </p>
          )}
        </>
      ) : (
        <fieldset disabled={busy} aria-label="共有アドレス空間の編集">
          <legend>
            {existing ? "共有プールの変更" : "共有アドレス空間の作成"}
          </legend>
          <div className="allocation-grid">
            <FormGroup
              label="共有アドレス空間 ID"
              fieldId="allocation-space-id"
            >
              <TextInput
                id="allocation-space-id"
                value={editing.id}
                isDisabled={existing}
                onChange={(_, id) => change({ id })}
              />
            </FormGroup>
            <FormGroup
              label="共有アドレス空間名"
              fieldId="allocation-space-name"
            >
              <TextInput
                id="allocation-space-name"
                value={editing.name}
                onChange={(_, name) => change({ name })}
              />
            </FormGroup>
          </div>
          <fieldset disabled={existing}>
            <legend>関連付ける Fabric・VRF</legend>
            {existing
              ? editing.members.map((m) => (
                  <p key={`${m.fabric_id}/${m.vrf_id}`}>
                    {m.fabric_name || m.fabric_id} / {m.vrf_name || m.vrf_id} /
                    L3VNI {m.l3vni ?? "未確認"}
                  </p>
                ))
              : members.map((m) => (
                  <Checkbox
                    key={m.key}
                    id={`space-member-${m.fabric_id}-${m.id}`}
                    label={`${m.fabric_name || m.fabric_id} / ${m.name} / L3VNI ${m.l3vni ?? "未確認"}${m.address_space_id ? "（共有設定済み）" : ""}`}
                    isDisabled={!!m.address_space_id}
                    isChecked={editing.members.some(
                      (v) => v.fabric_id === m.fabric_id && v.vrf_id === m.id,
                    )}
                    onChange={(_, value) =>
                      change({
                        members: value
                          ? [
                              ...editing.members,
                              {
                                fabric_id: m.fabric_id,
                                vrf_id: m.id,
                                fabric_name: m.fabric_name,
                                vrf_name: m.name,
                                l3vni: m.l3vni,
                              },
                            ]
                          : editing.members.filter(
                              (v) =>
                                v.fabric_id !== m.fabric_id ||
                                v.vrf_id !== m.id,
                            ),
                      })
                    }
                  />
                ))}
            {!members.length && (
              <p>先に「VNI・IP 割当プール」で VRF を登録してください。</p>
            )}
          </fieldset>
          <p>
            初回登録後のメンバー追加・削除・解除は今回の対象外です。未解除の予約・計画がある
            VRF は統合できません。観測済みの重複 CIDR
            を同一サービスとみなして自動統合することもありません。
          </p>
          <div className="allocation-grid">
            {([4, 6] as const).map((af) => (
              <section key={af}>
                <RangeRows
                  label={`共有 IPv${af} CIDR`}
                  values={editing[`ipv${af}_ranges`]}
                  change={(value) => change({ [`ipv${af}_ranges`]: value })}
                />
                <label>
                  IPv{af} 除外 CIDR
                  <TextInput
                    aria-label={`共有 IPv${af} 除外 CIDR`}
                    value={editing[`ipv${af}_exclusions`].join(", ")}
                    onChange={(_, value) =>
                      change({ [`ipv${af}_exclusions`]: words(value) })
                    }
                  />
                </label>
                <label>
                  許可 Prefix
                  <TextInput
                    aria-label={`共有 IPv${af} 許可 Prefix`}
                    value={editing[`ipv${af}_prefixes`].join(", ")}
                    onChange={(_, value) =>
                      change({
                        [`ipv${af}_prefixes`]: words(value).map((n) =>
                          Number(n.replace(/^\//, "")),
                        ),
                      })
                    }
                  />
                </label>
              </section>
            ))}
          </div>
          <FormGroup
            label="共有設定の変更理由"
            fieldId="allocation-space-reason"
          >
            <TextInput
              id="allocation-space-reason"
              value={reason}
              onChange={(_, v) => {
                setReason(v);
                setPreview(false);
                setChecked(false);
              }}
            />
          </FormGroup>
          <Button
            isDisabled={
              !editing.id.trim() ||
              !editing.name.trim() ||
              !reason.trim() ||
              editing.members.length < 2
            }
            onClick={() => {
              setPreview(true);
              setChecked(false);
            }}
          >
            共有設定の変更内容を確認
          </Button>
          {preview && (
            <section aria-label="共有設定の保存前確認">
              <h3>保存前の確認</h3>
              <p>
                {editing.name} / ID：{editing.id}
              </p>
              <div className="alred-table-scroll">
                <table className="alred-data-table">
                  <thead>
                    <tr>
                      <th>Fabric</th>
                      <th>VRF</th>
                      <th>L3VNI</th>
                    </tr>
                  </thead>
                  <tbody>
                    {editing.members.map((m) => (
                      <tr key={`${m.fabric_id}/${m.vrf_id}`}>
                        <td>{m.fabric_name || m.fabric_id}</td>
                        <td>{m.vrf_name || m.vrf_id}</td>
                        <td>{m.l3vni ?? "未確認"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h4>各 VRF の現在の IP 設定</h4>
              <div className="alred-table-scroll">
                <table className="alred-data-table">
                  <thead>
                    <tr>
                      <th>Fabric / VRF</th>
                      <th>AF</th>
                      <th>現在の CIDR</th>
                      <th>現在の除外 CIDR</th>
                      <th>現在の許可 Prefix</th>
                    </tr>
                  </thead>
                  <tbody>
                    {editing.members.flatMap((m) => {
                      const previous = members.find(
                        (v) => v.fabric_id === m.fabric_id && v.id === m.vrf_id,
                      );
                      return ([4, 6] as const).map((af) => (
                        <tr key={`${m.fabric_id}/${m.vrf_id}/${af}`}>
                          <td>
                            {m.fabric_name || m.fabric_id} /{" "}
                            {m.vrf_name || m.vrf_id}
                          </td>
                          <td>IPv{af}</td>
                          <td>
                            {previous?.[`ipv${af}_ranges`].join(", ") || "なし"}
                          </td>
                          <td>
                            {previous?.[`ipv${af}_exclusions`].join(", ") ||
                              "なし"}
                          </td>
                          <td>
                            {previous?.[`ipv${af}_prefixes`]
                              .map((n) => `/${n}`)
                              .join(", ") || "なし"}
                          </td>
                        </tr>
                      ));
                    })}
                  </tbody>
                </table>
              </div>
              <h4>保存後の共通 IP 設定</h4>
              <div className="alred-table-scroll">
                <table className="alred-data-table">
                  <thead>
                    <tr>
                      <th>AF</th>
                      <th>共通 CIDR</th>
                      <th>共通の除外 CIDR</th>
                      <th>共通の許可 Prefix</th>
                    </tr>
                  </thead>
                  <tbody>
                    {([4, 6] as const).map((af) => (
                      <tr key={af}>
                        <td>IPv{af}</td>
                        <td>
                          {editing[`ipv${af}_ranges`].join(", ") || "なし"}
                        </td>
                        <td>
                          {editing[`ipv${af}_exclusions`].join(", ") || "なし"}
                        </td>
                        <td>
                          {editing[`ipv${af}_prefixes`]
                            .map((n) => `/${n}`)
                            .join(", ") || "なし"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p>
                参加 VRF の IP 範囲・除外・Prefix
                を、この共有設定で一元管理します。既存の個別設定は置き換わります。入力の整合性・予約状態・保存済み
                Config は保存時に検証します。
              </p>
              <Checkbox
                id="allocation-space-confirm"
                label="同じアドレス空間として管理する VRF と IP 範囲を確認しました"
                isChecked={checked}
                onChange={(_, v) => setChecked(v)}
              />
              <FormGroup
                label="自分の現在のパスワード"
                fieldId="allocation-space-password"
              >
                <TextInput
                  id="allocation-space-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(_, v) => setPassword(v)}
                />
              </FormGroup>
              <Button
                isDisabled={!checked || !password}
                onClick={() => void save()}
              >
                共有アドレス空間を保存
              </Button>
              {data.project_directory && settings && (
                <EquivalentCLI
                  code={allocationCLI(
                    data.project_directory,
                    `address-space --space-id ${shell(editing.id)} --file "$allocation_input" --expected-revision ${data.revision} --reason ${shell(reason)}`,
                    settings,
                  )}
                />
              )}
            </section>
          )}
          <Button
            variant="link"
            onClick={() => {
              setEditing(null);
              setError("");
              setPassword("");
            }}
          >
            共有設定の編集を閉じる
          </Button>
        </fieldset>
      )}
    </section>
  );
}

export function ResourceAllocation({
  project,
  scope,
  request,
  mode = "addresses",
}: {
  project: string;
  scope: string;
  request: Request;
  mode?: "addresses" | "reservations" | "admin";
}) {
  const [tick, setTick] = useState(0),
    [editing, setEditing] = useState<Pool | null>(null),
    [tab, setTab] = useState<string | number>("pools"),
    [notice, setNotice] = useState("");
  const { data, error, busy } = useSnapshot(
    project,
    scope,
    request,
    tick,
    mode === "addresses",
  );
  const reload = () => setTick((v) => v + 1);
  useEffect(() => {
    setEditing(null);
    setNotice("");
  }, [project, scope]);
  return (
    <section className="allocation-page">
      {mode === "admin" && <Title headingLevel="h1">IP・VNI・VLAN 管理</Title>}
      {!project && <p>Project を選択してください。</p>}
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      {busy && (
        <p role="status">割当台帳と保存済み Config を確認しています。</p>
      )}
      {project && (
        <Button
          variant="secondary"
          isDisabled={busy || !!editing}
          onClick={reload}
        >
          割当情報を再取得
        </Button>
      )}
      {data && (
        <details>
          <summary>表示ソースデータ</summary>
          <p>
            割当台帳 revision：{data.revision} / Config 照合 hash：
            {data.coverage.source_hash || "未確認"}
          </p>
          {data.source_data && <p>{data.source_data}</p>}
        </details>
      )}
      {data &&
        (mode === "addresses" ? (
          <>
            {data.ipam && (
              <IpamView
                view={data.ipam}
                project={project}
                scope={scope}
                request={request}
                reload={reload}
                sharing={(members) => (
                  <SharedAddressSpaces
                    data={data}
                    project={project}
                    scope={scope}
                    request={request}
                    reload={reload}
                    initial={members.map((m) => ({
                      fabric_id: m.fabric,
                      vrf_id: m.vrf_id!,
                      fabric_name: m.name,
                      vrf_name: m.vrf,
                      l3vni: m.vni,
                    }))}
                  />
                )}
              />
            )}
            <details>
              <summary>従来のプール・予約別アドレス一覧</summary>
              <Addresses data={data} />
            </details>
          </>
        ) : mode === "reservations" ? (
          <>
            {" "}
            <VlanPolicyPanel
              project={project}
              scope={scope}
              pools={data.pools}
              request={request}
            />
            <ReservationList
              data={data}
              project={project}
              scope={scope}
              request={request}
              reload={reload}
            />
          </>
        ) : data.can_manage ? (
          <>
            <p>
              割当管理権限を持つ利用者がレンジと除外を管理し、対象範囲の編集者が許可プール内で予約します。設定保存だけでは機器を変更しません。
            </p>
            <Tabs
              activeKey={tab}
              onSelect={(_, v) => {
                setTab(v);
                setEditing(null);
                if (v !== tab) reload();
              }}
            >
              <Tab
                eventKey="vlan-policy"
                title={<TabTitleText>VLAN プール・割当方針</TabTitleText>}
              >
                <VlanPolicyPanel
                  project={project}
                  scope={scope}
                  pools={data.pools}
                  request={request}
                />
              </Tab>
              <Tab
                eventKey="pools"
                title={<TabTitleText>VNI・IP 割当プール</TabTitleText>}
              >
                {editing ? (
                  <AllocationPoolEditor
                    key={editing.fabric_id}
                    project={project}
                    scope={scope}
                    pool={editing}
                    revision={data.revision}
                    directory={data.project_directory}
                    request={request}
                    onCancel={() => setEditing(null)}
                    onShared={() => {
                      setEditing(null);
                      setTab("address-spaces");
                    }}
                    onSaved={() => {
                      setEditing(null);
                      setNotice(
                        "割当プールを保存しました。以前の未確定候補は使用できません。",
                      );
                      reload();
                    }}
                  />
                ) : (
                  <div className="allocation-grid">
                    {data.pools.map((p) => (
                      <Card key={p.fabric_id}>
                        <CardBody>
                          <h2>{p.fabric_name || p.fabric_id}</h2>
                          <p>
                            VLAN：
                            {p.vlan_policy
                              ? "VLAN 割当方針で管理中"
                              : "VLAN 割当方針が未設定"}
                          </p>
                          <Button
                            variant="link"
                            onClick={() => setTab("vlan-policy")}
                          >
                            VLAN プール・割当方針を開く
                          </Button>
                          <p>
                            L2VNI：
                            {p.l2vni_ranges.map(numericText).join(", ") ||
                              "未設定"}
                          </p>
                          <p>
                            L3VNI：
                            {p.l3vni_ranges.map(numericText).join(", ") ||
                              "未設定"}
                          </p>
                          <p>
                            VRF：
                            {p.vrfs.map((v) => v.name).join(", ") || "未設定"}
                          </p>
                          <Button
                            isDisabled={!p.can_manage}
                            onClick={() => setEditing(p)}
                          >
                            この Fabric のプールを編集
                          </Button>
                        </CardBody>
                      </Card>
                    ))}
                  </div>
                )}
              </Tab>
              <Tab
                eventKey="address-spaces"
                title={<TabTitleText>共有アドレス空間</TabTitleText>}
              >
                <SharedAddressSpaces
                  key={`${project}/${scope}`}
                  data={data}
                  project={project}
                  scope={scope}
                  request={request}
                  reload={reload}
                />
              </Tab>
              <Tab
                eventKey="reservations"
                title={<TabTitleText>予約・割当一覧</TabTitleText>}
              >
                <ReservationList
                  data={data}
                  project={project}
                  scope={scope}
                  request={request}
                  reload={reload}
                />
              </Tab>
              <Tab
                eventKey="history"
                title={<TabTitleText>操作履歴</TabTitleText>}
              >
                <p>
                  この参照範囲の割当台帳の記録です。取得済み履歴は最大 200
                  件です。
                </p>
                <div className="alred-table-scroll">
                  <table className="alred-data-table">
                    <thead>
                      <tr>
                        <th>日時（JST / UTC+9）</th>
                        <th>操作</th>
                        <th>実施者</th>
                        <th>対象</th>
                        <th>理由</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.history || []).map((h) => (
                        <tr key={h.revision}>
                          <td>{jst(h.created_at)}</td>
                          <td>{h.action}</td>
                          <td>{h.actor_name || h.actor}</td>
                          <td>{h.subject}</td>
                          <td>{h.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Tab>
            </Tabs>
          </>
        ) : (
          <Alert
            isInline
            variant="warning"
            title="プール設定は system admin のみ利用できます。"
          />
        ))}
    </section>
  );
}

export type AllocationSelection = {
  candidate?: any;
  targets: string[];
  id: string;
  revision: number;
  segments: Segment[];
  routing: Routing[];
};
export function OverlayAllocation({
  project,
  scope,
  request,
  targets,
  administrator,
  routing,
  reservation,
  onSelected,
  onReleased,
  enabled,
  poolRequest,
  deviceGroup,
  onBusy,
}: {
  project: string;
  scope: string;
  request: Request;
  targets: string[];
  administrator: boolean;
  routing: Routing[];
  reservation: AllocationSelection | null;
  onSelected: (v: AllocationSelection) => void;
  onReleased: () => void;
  enabled: boolean;
  deviceGroup?: string;
  poolRequest?: { vrf: string; nonce: number } | null;
  onBusy?: (busy: boolean) => void;
}) {
  const [vlanSelection, setVlanSelection] = useState<any>({});
  const earlyRequest = useRef(crypto.randomUUID());
  const [tick, setTick] = useState(0),
    [vrf, setVRF] = useState(""),
    [count, setCount] = useState(1),
    [v4, setV4] = useState("24"),
    [v6, setV6] = useState(""),
    [gateway, setGateway] = useState(true),
    [newL3, setNewL3] = useState(false),
    [requestedL3, setRequestedL3] = useState(""),
    [transitVlan, setTransitVlan] = useState(""),
    [reason, setReason] = useState(""),
    [candidate, setCandidate] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [editorVRF, setEditorVRF] = useState<string | null>(null),
    [releaseReason, setReleaseReason] = useState("");
  const generation = useRef(0);
  useEffect(() => {
    onBusy?.(busy);
  }, [busy]);
  useEffect(() => {
    if (poolRequest && administrator && !reservation)
      setEditorVRF(poolRequest.vrf);
  }, [poolRequest?.nonce]);
  const {
    data,
    error: loadError,
    busy: loading,
  } = useSnapshot(project, scope, request, tick);
  const pool =
    data?.pools.length === 1 && data.pools[0].scope_id === scope
      ? data.pools[0]
      : null;
  const chosen = pool?.vrfs.find((v) => v.id === vrf);
  const traditionalRule = pool?.vlan_policy?.spec.traditional_l3;
  const canCreateTraditional = traditionalRule?.allow_create &&
    pool?.roles?.some(role => traditionalRule.roles.includes(role));
  useEffect(() => {
    if (chosen && v4 && !chosen.ipv4_prefixes.includes(Number(v4)))
      setV4(chosen.ipv4_prefixes[0]?.toString() || "");
    if (chosen && v6 && !chosen.ipv6_prefixes.includes(Number(v6)))
      setV6(chosen.ipv6_prefixes[0]?.toString() || "");
  }, [chosen]);
  useEffect(() => {
    generation.current++;
    setCandidate(null);
    setError("");
  }, [
    project,
    scope,
    targets.join("\0"),
    vrf,
    count,
    v4,
    v6,
    gateway,
    newL3,
    requestedL3,
    transitVlan,
    canCreateTraditional,
    data?.revision,
    vlanSelection,
    deviceGroup,
  ]);
  useEffect(() => {
    if (!newL3 && pool && !pool.vrfs.some((v) => v.id === vrf))
      setVRF(pool.vrfs[0]?.id || "");
  }, [pool, newL3]);
  const req = {
    fabric_id: pool?.fabric_id,
    vrf_id: gateway ? vrf : "",
    count,
    ipv4_prefix: gateway && v4 ? Number(v4) : null,
    ipv6_prefix: gateway && v6 ? Number(v6) : null,
    new_l3vni: gateway && newL3,
    ...(gateway && newL3 && requestedL3 !== "" ? { requested_l3vni: Number(requestedL3) } : {}),
    ...(gateway && newL3 && canCreateTraditional && transitVlan !== "" ? { transit_vlan: Number(transitVlan) } : {}),
    targets,
  };
  async function getCandidate() {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      const value = await request(
        `projects/${project}/allocations/${count > 0 ? "vlan-candidates" : "candidates"}`,
        {
          scope_id: scope,
          request: req,
          ...(count > 0 ? { selection: vlanSelection } : {}),
        },
      );
      earlyRequest.current = crypto.randomUUID();
      const resolved = value.candidate || value;
      if (ticket === generation.current)
        setCandidate({
          ...resolved,
          rawCandidate: value.candidate,
          statistics: value.statistics,
          segments: resolved.segments.map((s: any) =>
            normalizeSegment(s, resolved.l3vni),
          ),
          request: req,
        });
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function applyReservation(r: any, revision: number) {
    const chosenVRF = r.vrf_name || r.request.vrf_id;
    const withGateway =
      r.request.ipv4_prefix != null || r.request.ipv6_prefix != null;
    const rs: Routing[] = r.new_l3vni && r.l3vni && !r.segments.length
      ? [{ vrf: chosenVRF, vni: r.l3vni, transitVlan: r.transit_vlan, ipv4: true, ipv6: false }]
      : [];
    const segments: Segment[] = r.segments.map((raw: any) => {
      const item = normalizeSegment(raw, r.l3vni);
      if (
        r.new_l3vni &&
        item.l3vni &&
        !rs.some((value) => value.vrf === chosenVRF)
      )
        rs.push({
          vrf: chosenVRF,
          vni: item.l3vni,
          ipv4: !!item.ipv4_gateway,
          ipv6: !!item.ipv6_gateway,
        });
      return {
        vlan: item.vlan ?? Object.values(item.vlan_assignments || {})[0],
        vlan_assignments: item.vlan_assignments,
        vni: item.l2vni,
        name: "",
        gateway: withGateway,
        vrf: withGateway ? chosenVRF : "",
        mode: r.new_l3vni ? "new" : "existing",
        ipv4: item.ipv4_gateway || "",
        ipv6: item.ipv6_gateway || "",
      };
    });
    setVRF(r.request.vrf_id);
    setCount(r.request.count);
    setV4(r.request.ipv4_prefix?.toString() || "");
    setV6(r.request.ipv6_prefix?.toString() || "");
    setGateway(withGateway || r.new_l3vni);
    setNewL3(r.new_l3vni);
    setRequestedL3(r.request.requested_l3vni?.toString() || "");
    setTransitVlan(r.transit_vlan?.toString() || "");
    setCandidate(null);
    setEditorVRF(null);
    onSelected({
      id: r.id || "",
      candidate: r.rawCandidate,
      revision,
      segments,
      routing: rs,
      targets: r.request.targets,
    });
  }
  async function reserve() {
    if (!candidate) return;
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      const value = candidate.rawCandidate
        ? await request(`projects/${project}/allocations/vlan-early`, {
            scope_id: scope,
            fabric_id: pool?.fabric_id,
            candidate: candidate.rawCandidate,
            request_id: earlyRequest.current,
            reason,
          })
        : await request(`projects/${project}/allocations/reserve`, {
            scope_id: scope,
            request: candidate.request,
            expected_revision: candidate.revision,
            candidate_hash: candidate.candidate_hash,
            reason,
          });
      if (ticket !== generation.current) return;
      applyReservation(value.reservation, value.revision);
      setCandidate(null);
      setTick((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
      setCandidate(null);
    } finally {
      setBusy(false);
    }
  }
  async function release() {
    if (!reservation || !data) return;
    if (reservation.candidate) {
      onReleased();
      return;
    }
    setBusy(true);
    setError("");
    try {
      await request(
        `projects/${project}/allocations/${reservation.id}/release`,
        {
          scope_id: scope,
          expected_revision: data.revision,
          reason: releaseReason,
        },
      );
      onReleased();
      setReleaseReason("");
      setTick((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="Overlay の自動アサイン" className="allocation-page">
      <Title headingLevel="h2">IP・VNI・VLAN の自動アサイン</Title>
      <p>
        VLAN 割当方針と VNI・IP プールから候補を確認して計画へ反映します。 L2
        の候補は承認申請時に予約します。必要な場合は先行予約もできます。
        プール未設定でも、手入力による VRF／L3VNI 作成は利用できます。
      </p>
      {pool &&
        (!!pool.vlan_policy ||
          pool.l2vni_ranges.length > 0 ||
          pool.l3vni_ranges.length > 0 ||
          pool.vrfs.length > 0) && (
          <p>
            管理範囲内の値は自動アサイン結果から反映してください。管理範囲外の手入力も利用できます。
          </p>
        )}
      {(error || loadError) && (
        <Alert isInline variant="danger" title={error || loadError} />
      )}
      {loading && <p role="status">許可されたプールを確認しています。</p>}
      {data && <Coverage value={data.coverage} />}
      {data && !pool && (
        <Alert
          isInline
          variant="info"
          title="予約はヘッダーで単一 Fabric を選択してください。"
        />
      )}
      {pool && (
        <>
          <p>
            Fabric：{pool.fabric_name} / 設定 revision：{data!.revision}
          </p>
          {!pool.can_reserve && (
            <Alert
              isInline
              variant="warning"
              title="この範囲の予約には編集者以上と変更計画の権限が必要です。"
            />
          )}
          {!reservation &&
            pool.can_reserve &&
            data!.reservations.some(
              (r) => r.state === "reserved" && r.can_release,
            ) && (
              <section aria-label="保存済み予約を再利用">
                <h3>保存済み予約を使用</h3>
                <p>
                  予約した値と設定対象を復元します。追加の予約は作成しません。計画作成前に現在の
                  Config と照合します。
                </p>
                {data!.reservations
                  .filter((r) => r.state === "reserved" && r.can_release)
                  .map((r) => (
                    <div key={r.id}>
                      <p>
                        {r.owner} / {r.reason} / 対象：
                        {r.request.targets.join(", ")}
                      </p>
                      <Button
                        variant="secondary"
                        isDisabled={busy}
                        onClick={() => applyReservation(r, data!.revision)}
                      >
                        予約 {r.id} を再利用
                      </Button>
                    </div>
                  ))}
              </section>
            )}
          {reservation ? (
            <section aria-label="予約済みの入力">
              <Alert
                isInline
                variant="success"
                title={
                  reservation.candidate
                    ? "未予約の候補を計画へ反映しました"
                    : `予約 ${reservation.id} を入力へ反映しました`
                }
              >
                <p>
                  {reservation.candidate
                    ? "承認申請で資源を確保します。今は画面を閉じても予約は残りません。"
                    : "対象・入力値は固定します。変更する場合は先に予約を解除してください。計画作成後の解除は管理側で状態を確認してください。"}
                </p>
              </Alert>
              <FormGroup
                label="入力を変更するための予約解除理由"
                fieldId="overlay-release-reason"
              >
                <TextInput
                  id="overlay-release-reason"
                  value={releaseReason}
                  onChange={(_, v) => setReleaseReason(v)}
                />
              </FormGroup>
              <Button
                variant="secondary"
                isDisabled={
                  busy ||
                  (!reservation.candidate &&
                    (!releaseReason.trim() ||
                      !data?.reservations.find((r) => r.id === reservation.id)
                        ?.can_release))
                }
                onClick={() => void release()}
              >
                {reservation.candidate
                  ? "未予約候補を外して入力を変更"
                  : "予約を解除して入力を変更"}
              </Button>
            </section>
          ) : (
            <fieldset disabled={busy || !enabled || !pool.can_reserve}>
              {pool.vlan_policy && (
                <VlanSelection
                  policy={pool.vlan_policy}
                  value={vlanSelection}
                  onChange={setVlanSelection}
                />
              )}
              <legend>候補条件</legend>
              {!pool.vlan_policy && count > 0 && (
                <Alert
                  isInline
                  variant="warning"
                  title="VLAN 割当方針が未設定です。IAM と管理 → IP・VNI・VLAN 管理 → VLAN プール・割当方針で保存してください。"
                />
              )}
              {newL3 && count > 0 && (
                <Alert
                  isInline
                  variant="warning"
                  title="L3VNI の作成と L2 の自動割当は分けて実施してください。L3VNI 単独の場合はセグメント数を 0 にしてください。"
                />
              )}
              <Checkbox
                id="allocation-gateway"
                label="SVI／Gateway 用の IP も予約する"
                isChecked={gateway}
                onChange={(_, v) => setGateway(v)}
              />
              {gateway && (
                <>
                  <FormGroup
                    label={newL3 ? "新規 VRF 名または設定済みプールの VRF ID" : "許可プールの VRF"}
                    fieldId="allocation-overlay-vrf"
                  >
                    {newL3 ? (
                      <TextInput id="allocation-overlay-vrf" value={vrf} maxLength={128}
                        onChange={(_, value) => setVRF(value)} />
                    ) : <FormSelect
                      id="allocation-overlay-vrf"
                      value={vrf}
                      onChange={(_, v) => setVRF(v)}
                    >
                      <FormSelectOption value="" label="VRF を選択" />
                      {pool.vrfs.map((v) => (
                        <FormSelectOption
                          key={v.id}
                          value={v.id}
                          label={
                            v.name +
                            (v.address_space_id
                              ? `（共有：${v.address_space_name || v.address_space_id}）`
                              : "")
                          }
                        />
                      ))}
                    </FormSelect>}
                  </FormGroup>
                  {chosen?.address_space_id && (
                    <p>
                      共有アドレス空間：
                      {chosen.address_space_name || chosen.address_space_id}
                      。共有範囲内の観測済み・予約済み IP と照合します。他の
                      Fabric の設定を変更する操作ではありません。
                    </p>
                  )}
                  <Checkbox
                    id="allocation-new-l3"
                    label="VRF／L3VNI を単独で新規作成する"
                    isChecked={newL3}
                    onChange={(_, v) => {
                      setNewL3(v);
                      setRequestedL3("");
                      setTransitVlan("");
                      setCount(v ? 0 : 1);
                      if (v) {
                        setV4("");
                        setV6("");
                      }
                    }}
                  />
                  {newL3 && (
                    <FormGroup label="希望 L3VNI（空欄は空き若番）" fieldId="allocation-requested-l3vni">
                      <TextInput id="allocation-requested-l3vni" type="number" min={1} max={16777215}
                        value={requestedL3} onChange={(_, value) => setRequestedL3(value)} />
                    </FormGroup>
                  )}
                  {newL3 && canCreateTraditional && (
                    <FormGroup label="従来型 L3VNI の transit VLAN（任意）" fieldId="allocation-transit-vlan">
                      <TextInput id="allocation-transit-vlan" type="number" min={1} max={4094}
                        value={transitVlan} onChange={(_, value) => setTransitVlan(value)} />
                      <p>許可範囲：{traditionalRule.ranges.join("、")}。空欄の場合は VLAN を使用しない L3VNI を作成します。</p>
                    </FormGroup>
                  )}
                  <div className="allocation-grid">
                    <FormGroup
                      label="IPv4 セグメントサイズ"
                      fieldId="allocation-v4-prefix"
                    >
                      <FormSelect
                        id="allocation-v4-prefix"
                        value={v4}
                        onChange={(_, v) => setV4(v)}
                      >
                        <FormSelectOption value="" label="IPv4 なし" />
                        {(chosen?.ipv4_prefixes || []).map((n) => (
                          <FormSelectOption
                            key={n}
                            value={String(n)}
                            label={`/${n}`}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                    <FormGroup
                      label="IPv6 セグメントサイズ"
                      fieldId="allocation-v6-prefix"
                    >
                      <FormSelect
                        id="allocation-v6-prefix"
                        value={v6}
                        onChange={(_, v) => setV6(v)}
                      >
                        <FormSelectOption value="" label="IPv6 なし" />
                        {(chosen?.ipv6_prefixes || []).map((n) => (
                          <FormSelectOption
                            key={n}
                            value={String(n)}
                            label={`/${n}`}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                  </div>
                </>
              )}
              <FormGroup label="追加セグメント数" fieldId="allocation-count">
                <TextInput
                  id="allocation-count"
                  type="number"
                  min={newL3 ? 0 : 1}
                  max={8}
                  value={count}
                  onChange={(_, v) => setCount(Number(v))}
                />
              </FormGroup>
              <Button
                isDisabled={
                  !data?.coverage.complete ||
                  !targets.length ||
                  (gateway && (!vrf || (!newL3 && !v4 && !v6))) ||
                  (count > 0 && (!pool.vlan_policy || newL3)) ||
                  (count === 0 && !newL3) ||
                  count < 0 ||
                  count > 8
                }
                onClick={() => void getCandidate()}
              >
                自動アサイン候補を確認
              </Button>
              {data?.project_directory && pool && (
                <EquivalentCLI
                  code={allocationCLI(
                    data.project_directory,
                    count > 0
                      ? 'vlan-preview --request "$allocation_input"'
                      : 'preview --request "$allocation_input"',
                    count > 0
                      ? { request: req, selection: vlanSelection }
                      : req,
                  )}
                />
              )}
              {candidate && (
                <section aria-label="自動アサイン候補">
                  <h3>
                    {candidate.rawCandidate
                      ? "未予約の計画候補"
                      : "予約する候補"}
                  </h3>
                  {candidate.statistics && (
                    <VlanStatistics rows={candidate.statistics[0]} />
                  )}
                  {!candidate.rawCandidate && (
                    <p>VRF：{candidate.vrf_name} ／ L3VNI：{candidate.l3vni}
                      {candidate.transit_vlan != null && ` ／ transit VLAN：${candidate.transit_vlan}`}</p>
                  )}
                  {!!candidate.vlan_scope?.members?.length && (
                    <p>予約範囲：{candidate.vlan_scope.members.join(", ")}</p>
                  )}
                  <p>
                    まだ予約されていません。他の予約・設定・Config
                    が変更された場合は候補を取り直します。
                  </p>
                  <div className="alred-table-scroll">
                    <table className="alred-data-table">
                      <thead>
                        <tr>
                          <th>VLAN</th>
                          <th>L2VNI</th>
                          <th>L3VNI</th>
                          <th>IPv4 / Gateway</th>
                          <th>IPv6 / Gateway</th>
                        </tr>
                      </thead>
                      <tbody>
                        {candidate.segments.map((s: any, i: number) => (
                          <tr key={i}>
                            <td>
                              {s.vlan ??
                                Object.entries(s.vlan_assignments || {}).map(
                                  ([h, v]) => (
                                    <div key={h}>
                                      {h}: {String(v)}
                                    </div>
                                  ),
                                )}
                            </td>
                            <td>{s.l2vni}</td>
                            <td>
                              {s.l3vni
                                ? `${s.l3vni}（${newL3 ? "新規" : "既存"}）`
                                : "なし"}
                            </td>
                            <td>
                              {s.ipv4_subnet || "なし"}
                              <br />
                              {s.ipv4_gateway}
                            </td>
                            <td>
                              {s.ipv6_subnet || "なし"}
                              <br />
                              {s.ipv6_gateway}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {candidate.rawCandidate && (
                    <Button
                      onClick={() =>
                        applyReservation(candidate, candidate.revision)
                      }
                    >
                      未予約のまま計画へ反映
                    </Button>
                  )}
                  <FormGroup
                    label="予約理由・用途"
                    fieldId="allocation-reserve-reason"
                  >
                    <TextInput
                      id="allocation-reserve-reason"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                      maxLength={500}
                    />
                  </FormGroup>
                  <Button
                    isDisabled={!reason.trim()}
                    onClick={() => void reserve()}
                  >
                    {candidate.rawCandidate
                      ? "先に予約する（任意）"
                      : "一式を予約して入力へ反映"}
                  </Button>
                  {data?.project_directory && !candidate.rawCandidate && (
                    <EquivalentCLI
                      code={allocationCLI(
                        data.project_directory,
                        `reserve --request "$allocation_input" --expected-revision ${candidate.revision} --candidate-hash ${shell(candidate.candidate_hash)} --reason ${shell(reason)}`,
                        candidate.request,
                      )}
                    />
                  )}
                </section>
              )}
            </fieldset>
          )}
          {administrator && !reservation && (
            <section aria-label="VRF 作成時の任意プール設定">
              <h3>IP 割当プール（任意・admin 設定）</h3>
              <p>
                新規 VRF
                のアドレスレンジは共通のプール編集フォームで登録できます。プール未設定は
                IP の自動アサインだけを制限します。
              </p>
              {routing
                .filter((r) => r.vrf.trim())
                .map((r) => (
                  <Button
                    key={r.vrf}
                    variant="secondary"
                    onClick={() => setEditorVRF(r.vrf)}
                  >
                    {r.vrf} の IP プールを設定
                  </Button>
                ))}
              <Button variant="link" onClick={() => setEditorVRF("")}>
                この Fabric の割当プールを編集
              </Button>
            </section>
          )}
          {editorVRF !== null && data?.can_manage && (
            <AllocationPoolEditor
              key={editorVRF}
              project={project}
              scope={scope}
              pool={pool}
              revision={data.revision}
              directory={data.project_directory}
              request={request}
              initialVRF={editorVRF}
              onCancel={() => setEditorVRF(null)}
              onSaved={() => {
                setEditorVRF(null);
                setCandidate(null);
                setTick((v) => v + 1);
              }}
            />
          )}
        </>
      )}
    </section>
  );
}
