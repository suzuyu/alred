import React from "react";
import {
  Button,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
export type VlanPool = {
  id: string;
  name: string;
  scope: string;
  group_id: string;
  members: string[];
  ranges: string[];
  exclusions: string[];
  roles: string[];
  default: boolean;
};
const words = (s: string) => s.split(/[\s,]+/).filter(Boolean);
export function VlanPoolEditor({
  pools,
  onChange,
  groups = [],
}: {
  groups?: { id: string; name: string; hosts: string[] }[];
  pools: VlanPool[];
  onChange: (v: VlanPool[]) => void;
}) {
  return (
    <section aria-label="VLAN 予約範囲と IAM">
      <h3>VLAN 予約範囲と IAM</h3>
      <p>
        プールごとに複数範囲を指定できます。グループの全メンバーは管理者がここで固定します。部分投入でも全メンバーを予約範囲にします。有効な予約があるプールの変更は保留します。
      </p>
      {pools.map((p, i) => {
        const set = (value: Partial<VlanPool>) =>
          onChange(
            pools.map((old, n) => (n === i ? { ...old, ...value } : old)),
          );
        const input = (
          label: string,
          value: string,
          action: (v: string) => void,
        ) => (
          <label>
            {label}
            <TextInput
              aria-label={`${label} ${i + 1}`}
              value={value}
              onChange={(_, v) => action(v)}
            />
          </label>
        );
        return (
          <fieldset key={i}>
            <legend>VLAN プール {i + 1}</legend>
            {input("プール ID", p.id, (id) => set({ id }))}
            {input("プール名", p.name, (name) => set({ name }))}
            <label>
              重複排除範囲
              <FormSelect
                aria-label={`重複排除範囲 ${i + 1}`}
                value={p.scope}
                onChange={(_, scope) =>
                  set({ scope, members: [], group_id: "" })
                }
              >
                <FormSelectOption value="fabric" label="Fabric 全体" />
                <FormSelectOption
                  value="vpc"
                  label="vPC ペア（別ペアで番号を再利用）"
                />
                <FormSelectOption
                  value="device_group"
                  label="デバイスグループ全体"
                />
              </FormSelect>
            </label>
            {p.scope === "device_group" && (
              <>
                <label>
                  既存グループから予約範囲をコピー
                  <FormSelect
                    aria-label={`既存グループ ${i + 1}`}
                    value=""
                    onChange={(_, id) => {
                      const group = groups.find((g) => g.id === id);
                      if (group) set({ group_id: id, members: group.hosts });
                    }}
                  >
                    <FormSelectOption value="" label="グループを選択" />
                    {groups.map((g, n) => (
                      <FormSelectOption
                        key={n}
                        value={g.id}
                        label={`${g.name}（${g.hosts.length} 台）`}
                      />
                    ))}
                  </FormSelect>
                </label>
                {input("デバイスグループ ID", p.group_id, (group_id) =>
                  set({ group_id }),
                )}
                {input("予約範囲の全ホスト名", p.members.join(", "), (v) =>
                  set({ members: words(v) }),
                )}
              </>
            )}
            {input("許可 VLAN 範囲（複数可）", p.ranges.join(", "), (v) =>
              set({ ranges: words(v) }),
            )}
            {input("除外 VLAN 範囲", p.exclusions.join(", "), (v) =>
              set({ exclusions: words(v) }),
            )}
            <label>
              予約可能ロール
              <FormSelect
                aria-label={`予約可能ロール ${i + 1}`}
                value={p.roles.includes("editor") ? "editor" : "owner"}
                onChange={(_, v) =>
                  set({
                    roles:
                      v === "editor"
                        ? ["owner", "administrator", "editor"]
                        : ["owner"],
                  })
                }
              >
                <FormSelectOption
                  value="editor"
                  label="オーナー・管理者・編集者"
                />
                <FormSelectOption value="owner" label="オーナーのみ" />
              </FormSelect>
            </label>
            <Checkbox
              id={`vlan-pool-default-${i}`}
              label="この範囲の既定プール"
              isChecked={p.default}
              onChange={(_, v) => set({ default: v })}
            />
            <Button
              variant="link"
              onClick={() => onChange(pools.filter((_, n) => n !== i))}
            >
              VLAN プール {i + 1} を削除
            </Button>
          </fieldset>
        );
      })}
      <Button
        variant="secondary"
        onClick={() =>
          onChange([
            ...pools,
            {
              id: "",
              name: "",
              scope: "vpc",
              members: [],
              group_id: "",
              ranges: [],
              exclusions: [],
              roles: ["owner", "administrator", "editor"],
              default: false,
            },
          ])
        }
      >
        VLAN プールを追加
      </Button>
    </section>
  );
}
