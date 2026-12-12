import React from "react";
import {
  Button,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

export type Segment = {
  vlan_assignments?: Record<string, number>;
  vlan: number;
  vni: number;
  name: string;
  gateway: boolean;
  vrf: string;
  mode: string;
  ipv4: string;
  ipv6: string;
  mtu?: number;
  ipv6_link_local?: string;
  ipv6_nd_suppress_ra?: boolean;
};
type BgpOptions = {
  direct?: string;
  static?: string;
  maximum_paths_ibgp?: number;
};
export type Routing = {
  vrf: string;
  vni: number;
  transitVlan?: number;
  ipv4: boolean;
  ipv6: boolean;
  bgp4?: BgpOptions;
  bgp6?: BgpOptions;
};
export const segment = (n = 0): Segment => ({
  vlan: 20 + n,
  vni: 10020 + n,
  name: "",
  gateway: false,
  vrf: "",
  mode: "existing",
  ipv4: "",
  ipv6: "",
});
const bgpSpec = (options?: BgpOptions) =>
  options
    ? {
        ...(options.direct
          ? { redistribute_direct: { route_map: options.direct } }
          : {}),
        ...(options.static
          ? { redistribute_static: { route_map: options.static } }
          : {}),
        ...(options.maximum_paths_ibgp != null
          ? { maximum_paths_ibgp: options.maximum_paths_ibgp }
          : {}),
      }
    : {};
const addresses = (s: string) => s.split(/[\s,]+/).filter(Boolean);

export function resourceSpec(
  segments: Segment[],
  routing: Routing[],
  targets: object,
) {
  return {
    l2vnis: segments.map((v) => {
      const l3 = routing.find((r) => r.vrf === v.vrf);
      return {
        vni: v.vni,
        ...(v.vlan_assignments ? {} : { default_vlan: v.vlan }),
        ...(v.name ? { vlan_name: v.name } : {}),
        targets: v.vlan_assignments
          ? {
              devices: Object.fromEntries(
                Object.entries(v.vlan_assignments).map(([h, vlan]) => [
                  h,
                  { vlan },
                ]),
              ),
            }
          : targets,
        ...(v.gateway
          ? {
              vrf: v.vrf,
              ...(v.mode === "new" && l3 ? { l3vni: l3.vni } : {}),
              svi: {
                ...(v.mtu != null ? { mtu: v.mtu } : {}),
                ...(v.ipv6.trim()
                  ? {
                      ipv6_link_local: v.ipv6_link_local || "fe80::1",
                      ipv6_nd_suppress_ra: v.ipv6_nd_suppress_ra ?? true,
                    }
                  : {}),
                ...(v.ipv4.trim() ? { ipv4_addresses: addresses(v.ipv4) } : {}),
                ...(v.ipv6.trim() ? { ipv6_addresses: addresses(v.ipv6) } : {}),
              },
            }
          : {}),
      };
    }),
    l3vnis: routing.map((r) => ({
      vrf: r.vrf,
      vni: r.vni,
      ...(r.transitVlan != null ? {mode: "traditional_vlan_svi", default_vlan: r.transitVlan} : {}),
      targets,
      address_families: {
        ...(r.ipv4 ? { ipv4: bgpSpec(r.bgp4) } : {}),
        ...(r.ipv6 ? { ipv6: bgpSpec(r.bgp6) } : {}),
      },
    })),
  };
}
export function resourceError(segments: Segment[], routing: Routing[]) {
  if (!segments.length && !routing.length)
    return "L2VNI または L3VNI を追加してください。";
  if (new Set(routing.map((r) => r.vrf.trim())).size !== routing.length)
    return "新規 VRF 名が重複しています。";
  for (const [i, r] of routing.entries()) {
    if (!r.vrf.trim() || (!r.ipv4 && !r.ipv6))
      return `L3VNI ${i + 1}: VRF とアドレスファミリーを指定してください。`;
  }
  for (const [i, v] of segments.entries()) {
    if (!v.gateway) continue;
    if (!v.vrf.trim() || (!v.ipv4.trim() && !v.ipv6.trim()))
      return `L2VNI ${i + 1}: VRF と IPv4／IPv6 Gateway のいずれかを指定してください。`;
    const r = routing.find((r) => r.vrf === v.vrf);
    if (v.mode === "existing" && r)
      return `L2VNI ${i + 1}: 同じ VRF が新規作成欄にあります。所属方式を確認してください。`;
    if (
      v.mode === "new" &&
      (!r || (v.ipv4.trim() && !r.ipv4) || (v.ipv6.trim() && !r.ipv6))
    )
      return `L2VNI ${i + 1}: 参照する新規 VRF と Gateway に必要なアドレスファミリーを L3VNI 欄で指定してください。`;
  }
  return "";
}

export function OverlayResources({
  segments,
  routing,
  changeSegments,
  changeRouting,
  lockedResources = false,
}: {
  lockedResources?: boolean;
  segments: Segment[];
  routing: Routing[];
  changeSegments: (v: Segment[]) => void;
  changeRouting: (v: Routing[]) => void;
}) {
  const field = (
    label: string,
    value: string | number,
    update: (v: string) => void,
    type: "text" | "number" = "text",
    advanced = false,
  ) => (
    <label style={{ display: "block" }}>
      {label}
      <TextInput
        aria-label={label}
        isDisabled={lockedResources && !advanced}
        type={type}
        value={value}
        onChange={(_, v) => update(v)}
      />
    </label>
  );
  return (
    <>
      <Title headingLevel="h2">2. L2VNI・SVI</Title>
      <p>
        セグメントごとに SVI と所属 VRF を指定します。IPv4 のみ・IPv6
        のみ・両方に対応します。複数 CIDR はカンマで区切ります。
      </p>
      {segments.map((s, i) => {
        const set = (patch: Partial<Segment>) =>
          changeSegments(
            segments.map((v, n) => (n === i ? { ...v, ...patch } : v)),
          );
        return (
          <fieldset key={i}>
            <legend>L2VNI {i + 1}</legend>
            {s.vlan_assignments ? (
              <details open>
                <summary>機器別 VLAN 配置（割当候補で固定）</summary>
                <ul>
                  {Object.entries(s.vlan_assignments).map(([host, vlan]) => (
                    <li key={host}>
                      {host}：VLAN {vlan}
                    </li>
                  ))}
                </ul>
              </details>
            ) : (
              field(
                `VLAN ID ${i + 1}`,
                s.vlan,
                (v) => set({ vlan: Number(v) }),
                "number",
              )
            )}
            {field(
              `L2VNI ${i + 1}`,
              s.vni,
              (v) => set({ vni: Number(v) }),
              "number",
            )}
            {field(`VLAN 名 ${i + 1}`, s.name, (v) => set({ name: v }))}
            <Checkbox
              isDisabled={lockedResources}
              id={`gateway-${i}`}
              label={`SVI／Gateway を作成する ${i + 1}`}
              isChecked={s.gateway}
              onChange={(_, v) => set({ gateway: v })}
            />
            {s.gateway && (
              <>
                <label>
                  SVI の所属 VRF {i + 1}
                  <FormSelect
                    isDisabled={lockedResources}
                    aria-label={`SVI の所属 VRF ${i + 1}`}
                    value={s.mode}
                    onChange={(_, v) => set({ mode: v, vrf: "" })}
                  >
                    <FormSelectOption
                      value="existing"
                      label="既存 VRF を使用"
                    />
                    <FormSelectOption
                      value="new"
                      label="下の新規 VRF・L3VNI を参照"
                    />
                  </FormSelect>
                </label>
                {s.mode === "existing" ? (
                  <>
                    {field(`VRF ${i + 1}`, s.vrf, (v) => set({ vrf: v }))}
                    <p>
                      全対象の before Config で確認します。既存 VRF・L3VNI・BGP
                      は変更しません。
                    </p>
                  </>
                ) : (
                  <FormSelect
                    isDisabled={lockedResources}
                    aria-label={`新規 VRF ${i + 1}`}
                    value={s.vrf}
                    onChange={(_, v) => set({ vrf: v })}
                  >
                    <FormSelectOption
                      value=""
                      label="新規 L3VNI 欄で VRF を追加して選択"
                    />
                    {routing
                      .filter((r) => r.vrf)
                      .map((r, n) => (
                        <FormSelectOption key={n} value={r.vrf} label={r.vrf} />
                      ))}
                  </FormSelect>
                )}
                {field(`IPv4 anycast Gateway（CIDR）${i + 1}`, s.ipv4, (v) =>
                  set({ ipv4: v }),
                )}
                {field(`IPv6 anycast Gateway（CIDR）${i + 1}`, s.ipv6, (v) =>
                  set({ ipv6: v }),
                )}
                <details>
                  <summary>SVI 詳細設定 {i + 1}</summary>
                  {field(
                    `SVI MTU ${i + 1}`,
                    s.mtu ?? 9216,
                    (v) => set({ mtu: Number(v) }),
                    "number",
                    true,
                  )}
                  <p>
                    既定値 9216。IPv6 を使用する場合は 1280
                    以上を指定してください。
                  </p>
                  {s.ipv6.trim() && (
                    <>
                      {field(
                        `IPv6 link-local ${i + 1}`,
                        s.ipv6_link_local ?? "fe80::1",
                        (v) => set({ ipv6_link_local: v }),
                        "text",
                        true,
                      )}
                      <Checkbox
                        id={`suppress-ra-${i}`}
                        label={`IPv6 RA を抑制する ${i + 1}`}
                        isChecked={s.ipv6_nd_suppress_ra ?? true}
                        onChange={(_, v) => set({ ipv6_nd_suppress_ra: v })}
                      />
                      <p>
                        新規 SVI の設定です。抑制を外すと suppress-ra
                        を生成しません。既存 SVI の変更には使用しません。
                      </p>
                    </>
                  )}
                </details>
              </>
            )}
            <Button
              variant="link"
              isDisabled={lockedResources}
              onClick={() => changeSegments(segments.filter((_, n) => n !== i))}
            >
              L2VNI {i + 1} を削除
            </Button>
          </fieldset>
        );
      })}
      <Button
        variant="secondary"
        isDisabled={lockedResources || segments.length >= 8}
        onClick={() => changeSegments([...segments, segment(segments.length)])}
      >
        L2VNI を追加
      </Button>
      <Title headingLevel="h2">3. 新規 VRF・L3VNI（必要な場合のみ）</Title>
      <p>
        既存 VRF の利用だけなら追加不要です。L3VNI
        だけの計画も作成できます。全行に上の設定対象を使用します。現在のフォームは
        New L3VNI Mode です。
      </p>
      {routing.map((r, i) => {
        const set = (patch: Partial<Routing>) =>
          changeRouting(
            routing.map((v, n) => (n === i ? { ...v, ...patch } : v)),
          );
        return (
          <fieldset key={i}>
            <legend>新規 L3VNI {i + 1}</legend>
            {r.transitVlan != null && <p>予約した transit VLAN：{r.transitVlan}</p>}
            {field(`新規 VRF 名 ${i + 1}`, r.vrf, (v) => set({ vrf: v }))}
            {field(
              `L3VNI ${i + 1}`,
              r.vni,
              (v) => set({ vni: Number(v) }),
              "number",
            )}
            <Checkbox
              isDisabled={lockedResources}
              id={`l3-v4-${i}`}
              label={`IPv4 アドレスファミリー ${i + 1}`}
              isChecked={r.ipv4}
              onChange={(_, v) => set({ ipv4: v })}
            />
            <Checkbox
              isDisabled={lockedResources}
              id={`l3-v6-${i}`}
              label={`IPv6 アドレスファミリー ${i + 1}`}
              isChecked={r.ipv6}
              onChange={(_, v) => set({ ipv6: v })}
            />
            <details>
              <summary>BGP 詳細設定 {i + 1}</summary>
              <p>
                route-map
                本体は作成しません。対象全機器に存在する名前を指定してください。route-target
                は auto です。
              </p>
              {([4, 6] as const)
                .filter((af) => (af === 4 ? r.ipv4 : r.ipv6))
                .map((af) => {
                  const key = af === 4 ? "bgp4" : "bgp6";
                  const options = r[key] || {};
                  const patch = (v: BgpOptions) =>
                    set({ [key]: { ...options, ...v } });
                  return (
                    <fieldset key={af}>
                      <legend>IPv{af}</legend>
                      {field(
                        `IPv${af} direct route-map ${i + 1}`,
                        options.direct ?? `IPv${af}_REDISTRIBUTE_ALL`,
                        (v) => patch({ direct: v }),
                        "text",
                        true,
                      )}
                      {field(
                        `IPv${af} static route-map ${i + 1}`,
                        options.static ?? `IPv${af}_REDISTRIBUTE_ALL`,
                        (v) => patch({ static: v }),
                        "text",
                        true,
                      )}
                      {field(
                        `IPv${af} maximum-paths ibgp ${i + 1}`,
                        options.maximum_paths_ibgp ?? 4,
                        (v) => patch({ maximum_paths_ibgp: Number(v) }),
                        "number",
                        true,
                      )}
                    </fieldset>
                  );
                })}
            </details>
            <Button
              variant="link"
              isDisabled={lockedResources}
              onClick={() => changeRouting(routing.filter((_, n) => n !== i))}
            >
              L3VNI {i + 1} を削除
            </Button>
          </fieldset>
        );
      })}
      <Button
        variant="secondary"
        isDisabled={lockedResources || routing.length >= 8}
        onClick={() =>
          changeRouting([
            ...routing,
            { vrf: "", vni: 50001 + routing.length, ipv4: true, ipv6: false },
          ])
        }
      >
        L3VNI を追加
      </Button>
    </>
  );
}
