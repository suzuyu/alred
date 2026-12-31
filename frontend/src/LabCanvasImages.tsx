import React, { useEffect, useState } from "react";
import { plottedServers } from "./LabAttachment";

type Images = Record<string, { image: string }>;
type Profile = { topology: { kinds: Images; nodes: Images } };
type Endpoints = Record<string, string>;
type Defaults = Record<string, string>;
export type ImageProps = {
  imageDefaults: Defaults;
  readImages: (text: string, nodes: string[]) => Promise<Profile>;
};
const empty: Profile = { topology: { kinds: {}, nodes: {} } };
const names = (endpoints?: Endpoints) =>
  new Map(
    plottedServers(endpoints).map(({ row }) => [
      row.cluster || row.hostname,
      row.cluster ? "k8s-kind" : "linux",
    ]),
  );
export function useProfile(
  endpoints: Endpoints | undefined,
  read: ImageProps["readImages"],
) {
  const text = endpoints?.image_profile || "";
  const targets = names(endpoints);
  const key = JSON.stringify([text, [...targets.keys()].sort()]);
  const [result, set] = useState<{
    key: string;
    profile?: Profile;
    error?: string;
  }>();
  useEffect(() => {
    if (!text.trim()) return;
    let live = true;
    const timer = setTimeout(
      () =>
        read(text, [...targets.keys()]).then(
          (profile) => {
            if (live) set({ key, profile });
          },
          (error) => {
            if (live) set({ key, error: error.message });
          },
        ),
      150,
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [key]);
  const data: { error?: string; profile?: Profile } = !text.trim()
    ? { profile: empty }
    : result?.key === key
      ? result
      : {};
  return { ...data, targets };
}
export function effective(
  profile: Profile,
  name: string,
  kind: string,
  defaults: Defaults,
) {
  const { nodes, kinds } = profile.topology;
  if (Object.hasOwn(nodes, name))
    return { value: nodes[name].image, source: "個別指定" };
  if (kinds[kind])
    return { value: kinds[kind].image, source: "追加 Image YAML" };
  return { value: defaults[kind], source: "Lab 既定" };
}

export function useCanvasImages(
  endpoints: Endpoints | undefined,
  baseline: any,
  defaults: Defaults,
  read: ImageProps["readImages"],
) {
  const { profile, error, targets } = useProfile(endpoints, read);
  const before = useProfile(baseline?.endpoint_inputs, read);
  const previous = baseline?.profile?.topology.kinds;
  const oldDefaults: Defaults = {
    linux: previous?.linux?.image || defaults.legacyLinux,
    "k8s-kind": previous?.["k8s-kind"]?.image || defaults.legacyKind,
  };
  // undefined keeps the existing YAML untouched, null explicitly removes the override.
  const [choice, choose] = useState<string | null>();
  const validation = useProfile(
    typeof choice === "string"
      ? {
          image_profile: JSON.stringify({
            topology: { kinds: { linux: { image: choice } } },
          }),
        }
      : undefined,
    read,
  );
  const problem = !profile ? error || "追加 Image YAML を確認中…" : "";
  function apply(data: Endpoints, name: string, remove = false) {
    if (!profile || (!remove && choice === undefined)) return data;
    const nodes = { ...profile.topology.nodes };
    if (remove || choice == null) {
      if (!Object.hasOwn(nodes, name)) return data;
      delete nodes[name];
    } else nodes[name] = { image: choice };
    const kinds = profile.topology.kinds;
    const image_profile =
      Object.keys(kinds).length || Object.keys(nodes).length
        ? JSON.stringify({ topology: { kinds, nodes } }, null, 2)
        : "";
    return { ...data, image_profile };
  }
  function editor(name: string, cluster: boolean) {
    if (!profile) return <p role="status">{problem}</p>;
    const kind = cluster ? "k8s-kind" : "linux";
    const saved = effective(profile, name, kind, defaults);
    const inherited = profile.topology.kinds[kind]?.image || defaults[kind];
    const current =
      choice === undefined
        ? saved.source === "個別指定"
          ? saved.value
          : null
        : choice;
    const label = cluster ? "クラスタ Image" : "サーバー Image";
    return (
      <div className="composition-fields">
        <label>
          {label} の指定
          <select
            aria-label={label + " の指定"}
            value={current === null ? "inherit" : "override"}
            onChange={(e) =>
              choose(e.target.value === "inherit" ? null : inherited)
            }
          >
            <option value="inherit">既定を継承</option>
            <option value="override">個別指定</option>
          </select>
        </label>
        {current !== null && (
          <label>
            {label}（TAG または digest）
            <input
              aria-label={label}
              value={current}
              onChange={(e) => choose(e.target.value)}
            />
          </label>
        )}
        {validation.error && <span role="alert">{validation.error}</span>}
        <small style={{ overflowWrap: "anywhere" }}>
          {cluster ? "クラスタ全体に適用。" : ""}
          {choice !== undefined &&
            targets.has(name) &&
            "変更前 " + saved.value + " → "}
          適用予定　{current ?? inherited}
          {current === null &&
            profile.topology.kinds[kind] &&
            "（追加 Image YAML から継承）"}
        </small>
      </div>
    );
  }
  function summary() {
    if (problem) return <p role="status">{problem}</p>;
    const all = new Set([...before.targets.keys(), ...targets.keys()]);
    if (!all.size || !profile) return null;
    return (
      <details>
        <summary>Linux・kind の適用 Image と差分（{all.size} 件）</summary>
        {before.error && <p>変更前の Image を確認できません。{before.error}</p>}
        <ul style={{ overflowWrap: "anywhere" }}>
          {[...all].sort().map((name) => {
            const oldKind = before.targets.get(name),
              kind = targets.get(name);
            const old =
              oldKind && before.profile
                ? effective(before.profile, name, oldKind, oldDefaults)
                : undefined;
            const now = kind
              ? effective(profile, name, kind, defaults)
              : undefined;
            const changed =
              old &&
              (old.source !== now?.source ||
                old.value !== now?.value ||
                oldKind !== kind);
            return (
              <li key={name}>
                <strong>{name}</strong>　
                {changed && old.value + "（" + old.source + "） → "}
                {now ? now.value + "（" + now.source + "）" : "削除予定"}
              </li>
            );
          })}
        </ul>
      </details>
    );
  }
  return {
    apply,
    editor,
    summary,
    reset: () => choose(undefined),
    problem,
    blocked:
      !validation.profile ||
      !!problem ||
      (typeof choice === "string" && (!choice.trim() || /\s/.test(choice))),
  };
}
