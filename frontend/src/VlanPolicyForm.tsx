import React from "react";
import {
  Button,
  Checkbox,
  TextInput,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";

const modes: Record<string, string> = {
  vpc_pair: "vPC ペアごと",
  device_group: "Device Group 内で統一",
  shared_groups: "複数グループで統一",
  fabric: "Fabric 全体で統一",
};
const roles = { owner: "オーナー", administrator: "管理者", editor: "編集者" };
const clone = (v: any) => JSON.parse(JSON.stringify(v));
function Ranges({
  label,
  value,
  change,
}: {
  label: string;
  value: string[];
  change: (v: string[]) => void;
}) {
  return (
    <fieldset>
      <legend>{label}</legend>
      {value.map((v, i) => (
        <div key={i} className="allocation-range-row">
          <TextInput
            aria-label={`${label} ${i + 1}`}
            value={v}
            placeholder="100-199 または 100"
            onChange={(_, s) => change(value.map((x, n) => (n === i ? s : x)))}
          />
          <Button
            variant="link"
            aria-label={`${label} ${i + 1} を削除`}
            onClick={() => change(value.filter((_, n) => n !== i))}
          >
            削除
          </Button>
        </div>
      ))}
      <Button
        variant="secondary"
        isDisabled={value.length >= 128}
        onClick={() => change([...value, ""])}
      >
        {label} を追加
      </Button>
    </fieldset>
  );
}
function Choice({
  label,
  value,
  options,
  change,
  optional = false,
}: {
  label: string;
  value: string;
  options: Record<string, string>;
  change: (v: string) => void;
  optional?: boolean;
}) {
  return (
    <label>
      {label}
      <FormSelect
        aria-label={label}
        value={value || ""}
        onChange={(_, v) => change(v)}
      >
        <FormSelectOption
          value=""
          label={optional ? "この方式を許可しない" : "選択してください"}
        />
        {value && !options[value] && (
          <FormSelectOption value={value} label={`${value}（参照先を確認）`} />
        )}
        {Object.entries(options).map(([k, v]) => (
          <FormSelectOption key={k} value={k} label={v} />
        ))}
      </FormSelect>
    </label>
  );
}
function Checks({
  label,
  values,
  options,
  change,
}: {
  label: string;
  values: string[];
  options: Record<string, string>;
  change: (v: string[]) => void;
}) {
  return (
    <fieldset>
      <legend>{label}</legend>
      {Object.entries(options).map(([k, v]) => (
        <label key={k} style={{ display: "block" }}>
          <input
            type="checkbox"
            checked={values.includes(k)}
            onChange={(e) =>
              change(
                e.target.checked
                  ? [...values, k]
                  : values.filter((x) => x !== k),
              )
            }
          />{" "}
          {v}
        </label>
      ))}
    </fieldset>
  );
}
export function VlanPolicyForm({
  document,
  groups,
  disabled,
  onChange,
}: {
  document: any;
  groups: { file: string; name: string }[];
  disabled: boolean;
  onChange: (v: any) => void;
}) {
  const s = document.spec;
  const edit = (fn: (next: any) => void) => {
    const next = clone(document);
    fn(next.spec);
    onChange(next);
  };
  const add = (kind: string, prefix: string, value: any) =>
    edit((next) => {
      next[kind] ||= {};
      let i = 1;
      while (next[kind][`${prefix}-${i}`]) i++;
      next[kind][`${prefix}-${i}`] = value;
    });
  const rename = (kind: string, old: string, name: string) => {
    if (name === old || Object.hasOwn(s[kind], name)) return;
    edit((next) => {
      next[kind] = Object.fromEntries(
        Object.entries(next[kind]).map(([k, v]) => [k === old ? name : k, v]),
      );
      if (kind === "pools") {
        if (next.defaults.pool === old) next.defaults.pool = name;
        for (const group of Object.values(next.group_policies || {}) as any[]) {
          for (const mode of Object.keys(group.mode_pools)) {
            if (group.mode_pools[mode] === old) group.mode_pools[mode] = name;
          }
        }
        for (const rule of Object.values(next.shared_rules || {}) as any[]) {
          if (rule.pool === old) rule.pool = name;
        }
      } else if (kind === "group_policies") {
        for (const rule of Object.values(next.shared_rules || {}) as any[]) {
          rule.groups = rule.groups.map((g: string) => (g === old ? name : g));
        }
      } else if (kind === "shared_rules") {
        for (const group of Object.values(next.group_policies || {}) as any[]) {
          group.shared_rules = (group.shared_rules || []).map((r: string) =>
            r === old ? name : r,
          );
        }
      }
    });
  };
  const pools = Object.fromEntries(Object.keys(s.pools).map((k) => [k, k]));
  const groupOptions = Object.fromEntries(
    Object.keys(s.group_policies || {}).map((k) => [k, k]),
  );
  return (
    <fieldset
      className="allocation-editor"
      disabled={disabled}
      aria-label="VLAN 割当方針のフォーム"
    >
      <legend>割当方針の入力</legend>
      <p>
        範囲は複数指定できます。Device Group の範囲が未指定なら Fabric
        の既定範囲を使います。保存時に共通の検証を行います。
      </p>
      <div className="allocation-grid">
        <Ranges
          label="Fabric 許可 VLAN 範囲"
          value={s.fabric.allowed_ranges}
          change={(v) => edit((n) => (n.fabric.allowed_ranges = v))}
        />
        <Ranges
          label="Fabric 既定 VLAN 範囲"
          value={s.fabric.default_ranges}
          change={(v) => edit((n) => (n.fabric.default_ranges = v))}
        />
        <Ranges
          label="Fabric 除外 VLAN 範囲"
          value={s.fabric.exclusions || []}
          change={(v) => edit((n) => (n.fabric.exclusions = v))}
        />
      </div>
      <Choice
        label="Fabric の既定割当方式"
        value={s.defaults.mode}
        options={{ vpc_pair: modes.vpc_pair, fabric: modes.fabric }}
        change={(v) => edit((n) => (n.defaults.mode = v))}
      />
      <Choice
        label="Fabric の既定プール"
        value={s.defaults.pool}
        options={pools}
        change={(v) => edit((n) => (n.defaults.pool = v))}
      />
      <Checkbox
        id="vlan-default-override"
        label="利用者による割当方式の変更を許可する"
        isChecked={s.defaults.allow_mode_override !== false}
        onChange={(_, v) => edit((n) => (n.defaults.allow_mode_override = v))}
      />
      <h3>従来型 L3VNI の配置追加</h3>
      <Checkbox id="traditional-l3-enabled" label="既存 VLAN の再利用を許可する"
        isChecked={!!s.traditional_l3}
        onChange={(_, enabled) => edit((n) => {
          if (enabled) n.traditional_l3 = { ranges: [], roles: ["owner"] };
          else delete n.traditional_l3;
        })} />
      {s.traditional_l3 && <>
        <p>VLAN＋SVI 方式の VRF を別の Leaf に展開する際に使います。L2 用プールと重ならない範囲を指定してください。</p>
        <Checkbox id="vlan-traditional-create" label="この範囲を新規 VRF の transit VLAN にも使う"
          isChecked={s.traditional_l3.allow_create === true}
          onChange={(_, checked) => edit(n => {
            if (checked) n.traditional_l3.allow_create = true;
            else delete n.traditional_l3.allow_create;
          })} />
        <Ranges label="従来型 L3VNI 用 VLAN 範囲" value={s.traditional_l3.ranges} change={(v) => edit(n => n.traditional_l3.ranges = v)} />
        <Checks label="従来型 L3VNI 用の利用ロール" values={s.traditional_l3.roles} options={roles} change={(v) => edit(n => n.traditional_l3.roles = v)} />
      </>}
      <h3>L2VNI 用 VLAN プールと権限</h3>
      <p>
        現在の用途は Overlay L2VNI 用です。非 VNI 用の VLAN
        は範囲から外すか除外してください。
        すべてのプールで使用させない番号は「Fabric 除外 VLAN
        範囲」で保護します。 用途は vPC・Device Group
        などの割当単位とは別の設定です。
      </p>
      <p>
        プール ID・方針 ID・共通ルール ID
        の変更は、このフォーム内の参照先にも反映します。 既存 ID
        と同じ名前には変更できません。削除する場合は参照元も確認してください。
      </p>
      {Object.entries(s.pools).map(([key, v]: [string, any], i) => (
        <fieldset key={i}>
          <legend>VLAN プール {i + 1}</legend>
          <label>
            プール ID
            <TextInput
              aria-label={`VLAN プール ID ${i + 1}`}
              value={key}
              onChange={(_, name) => rename("pools", key, name)}
            />
          </label>
          <label>
            用途
            <TextInput
              aria-label={`プール ${i + 1} の用途`}
              value={
                v.purpose === undefined || v.purpose === "overlay_l2"
                  ? "Overlay L2VNI 用"
                  : `未対応：${v.purpose}`
              }
              readOnly
            />
          </label>
          <small>
            非 VNI 用途の割当は未対応です。YAML での用途省略も Overlay L2VNI
            用として扱います。
          </small>
          <Ranges
            label={`プール ${i + 1} VLAN 範囲`}
            value={v.ranges}
            change={(a) => edit((n) => (n.pools[key].ranges = a))}
          />
          <Ranges
            label={`プール ${i + 1} VLAN 除外`}
            value={v.exclusions || []}
            change={(a) => edit((n) => (n.pools[key].exclusions = a))}
          />
          <Checks
            label={`プール ${i + 1} の利用ロール`}
            values={v.roles}
            options={roles}
            change={(a) => edit((n) => (n.pools[key].roles = a))}
          />
          <Button
            variant="link"
            onClick={() => edit((n) => delete n.pools[key])}
          >
            VLAN プール {i + 1} を削除
          </Button>
        </fieldset>
      ))}
      <Button
        variant="secondary"
        onClick={() =>
          add("pools", "pool", {
            purpose: "overlay_l2",
            ranges: [...s.fabric.default_ranges],
            roles: ["owner", "administrator", "editor"],
          })
        }
      >
        VLAN プールを追加
      </Button>
      <h3>Device Group ごとの方針</h3>
      {!groups.length && (
        <p>
          この Fabric で利用できる Device Group がありません。IAM と管理 →
          機器台帳 → Device Group 設定で保存し、この画面を開き直してください。
        </p>
      )}
      {Object.entries(s.group_policies || {}).map(
        ([key, v]: [string, any], i) => (
          <fieldset key={i}>
            <legend>グループ方針 {i + 1}</legend>
            <label>
              方針 ID
              <TextInput
                aria-label={`グループ方針 ID ${i + 1}`}
                value={key}
                onChange={(_, name) => rename("group_policies", key, name)}
              />
            </label>
            <Choice
              label={`方針 ${i + 1} の Device Group`}
              value={`${v.group_ref.file}/${v.group_ref.name}`}
              options={Object.fromEntries(
                groups.map((g) => [
                  `${g.file}/${g.name}`,
                  `${g.name}（${g.file}）`,
                ]),
              )}
              change={(a) =>
                edit((n) => {
                  const g = groups.find((g) => `${g.file}/${g.name}` === a);
                  if (g) n.group_policies[key].group_ref = g;
                })
              }
            />
            <Choice
              label={`方針 ${i + 1} の既定方式`}
              value={v.default_mode}
              options={{
                vpc_pair: modes.vpc_pair,
                device_group: modes.device_group,
              }}
              change={(a) =>
                edit((n) => (n.group_policies[key].default_mode = a))
              }
            />
            <Checkbox
              id={`vlan-group-override-${i}`}
              label={`方針 ${i + 1} の方式変更を許可`}
              isChecked={v.allow_mode_override !== false}
              onChange={(_, a) =>
                edit((n) => (n.group_policies[key].allow_mode_override = a))
              }
            />
            <Checkbox
              id={`vlan-group-ranges-${i}`}
              label={`方針 ${i + 1} で個別範囲を指定`}
              isChecked={v.ranges !== undefined}
              onChange={(_, a) =>
                edit((n) => {
                  if (a)
                    n.group_policies[key].ranges = [...s.fabric.default_ranges];
                  else delete n.group_policies[key].ranges;
                })
              }
            />
            {v.ranges && (
              <Ranges
                label={`方針 ${i + 1} VLAN 範囲`}
                value={v.ranges}
                change={(a) => edit((n) => (n.group_policies[key].ranges = a))}
              />
            )}
            <Ranges
              label={`方針 ${i + 1} VLAN 除外`}
              value={v.exclusions || []}
              change={(a) =>
                edit((n) => (n.group_policies[key].exclusions = a))
              }
            />
            {["vpc_pair", "device_group", "fabric"].map((mode) => (
              <Choice
                key={mode}
                label={`方針 ${i + 1} ${modes[mode]}のプール`}
                value={v.mode_pools[mode]}
                optional
                options={pools}
                change={(a) =>
                  edit((n) => {
                    if (a) n.group_policies[key].mode_pools[mode] = a;
                    else delete n.group_policies[key].mode_pools[mode];
                  })
                }
              />
            ))}
            <Checks
              label={`方針 ${i + 1} が利用する共通ルール`}
              values={v.shared_rules || []}
              options={Object.fromEntries(
                Object.keys(s.shared_rules || {}).map((k) => [k, k]),
              )}
              change={(a) =>
                edit((n) => {
                  n.group_policies[key].shared_rules = a;
                  for (const [rule, value] of Object.entries(
                    n.shared_rules || {},
                  ) as [string, any][]) {
                    value.groups = value.groups.filter(
                      (g: string) => g !== key,
                    );
                    if (a.includes(rule)) value.groups.push(key);
                  }
                })
              }
            />
            <details>
              <summary>専用範囲（特定の方式だけに許可）</summary>
              {(v.exclusive_ranges || []).map((e: any, j: number) => (
                <fieldset key={j}>
                  <legend>専用範囲 {j + 1}</legend>
                  <Ranges
                    label={`方針 ${i + 1} 専用 ${j + 1} VLAN 範囲`}
                    value={e.ranges}
                    change={(a) =>
                      edit(
                        (n) =>
                          (n.group_policies[key].exclusive_ranges[j].ranges =
                            a),
                      )
                    }
                  />
                  <Checks
                    label={`専用範囲 ${j + 1} の許可方式`}
                    values={e.allowed_modes}
                    options={modes}
                    change={(a) =>
                      edit(
                        (n) =>
                          (n.group_policies[key].exclusive_ranges[
                            j
                          ].allowed_modes = a),
                      )
                    }
                  />
                  <Button
                    variant="link"
                    onClick={() =>
                      edit((n) =>
                        n.group_policies[key].exclusive_ranges.splice(j, 1),
                      )
                    }
                  >
                    専用範囲 {j + 1} を削除
                  </Button>
                </fieldset>
              ))}
              <Button
                variant="secondary"
                onClick={() =>
                  edit((n) =>
                    (n.group_policies[key].exclusive_ranges ||= []).push({
                      ranges: [...(v.ranges || s.fabric.default_ranges)],
                      allowed_modes: ["device_group"],
                    }),
                  )
                }
              >
                専用範囲を追加
              </Button>
            </details>
            <Button
              variant="link"
              onClick={() =>
                edit((n) => {
                  delete n.group_policies[key];
                  for (const rule of Object.values(
                    n.shared_rules || {},
                  ) as any[]) {
                    rule.groups = rule.groups.filter((g: string) => g !== key);
                  }
                })
              }
            >
              グループ方針 {i + 1} を削除
            </Button>
          </fieldset>
        ),
      )}
      <Button
        variant="secondary"
        isDisabled={!groups.length}
        onClick={() =>
          add("group_policies", "group", {
            group_ref: groups[0],
            default_mode: "device_group",
            mode_pools: {
              device_group: s.defaults.pool,
              vpc_pair: s.defaults.pool,
            },
          })
        }
      >
        グループ方針を追加
      </Button>
      <h3>複数グループの共通ルール</h3>
      {Object.entries(s.shared_rules || {}).map(
        ([key, v]: [string, any], i) => (
          <fieldset key={i}>
            <legend>共通ルール {i + 1}</legend>
            <label>
              ルール ID
              <TextInput
                aria-label={`共通ルール ID ${i + 1}`}
                value={key}
                onChange={(_, name) => rename("shared_rules", key, name)}
              />
            </label>
            <Checks
              label={`共通ルール ${i + 1} の参加方針（2 件以上）`}
              values={v.groups}
              options={groupOptions}
              change={(a) =>
                edit((n) => {
                  n.shared_rules[key].groups = a;
                  for (const [group, value] of Object.entries(
                    n.group_policies || {},
                  ) as [string, any][]) {
                    value.shared_rules = (value.shared_rules || []).filter(
                      (r: string) => r !== key,
                    );
                    if (a.includes(group)) value.shared_rules.push(key);
                  }
                })
              }
            />
            <Choice
              label={`共通ルール ${i + 1} のプール`}
              value={v.pool}
              options={pools}
              change={(a) => edit((n) => (n.shared_rules[key].pool = a))}
            />
            <Button
              variant="link"
              onClick={() =>
                edit((n) => {
                  delete n.shared_rules[key];
                  for (const group of Object.values(
                    n.group_policies || {},
                  ) as any[]) {
                    group.shared_rules = (group.shared_rules || []).filter(
                      (r: string) => r !== key,
                    );
                  }
                })
              }
            >
              共通ルール {i + 1} を削除
            </Button>
          </fieldset>
        ),
      )}
      <Button
        variant="secondary"
        onClick={() =>
          add("shared_rules", "shared", { groups: [], pool: s.defaults.pool })
        }
      >
        共通ルールを追加
      </Button>
    </fieldset>
  );
}
