import React, { useState } from "react";
import { Alert, Button } from "@patternfly/react-core";

import { CapabilityEditor, type Capability } from "./LabCapability";
type Project = { id: string; name: string };
type Image = {
  id: string;
  revision: number;
  allowed_projects: string[];
  inspection: { reference: string };
};
type Allocation = { cpu?: number; memory_mib?: number };
type Preferences = {
  profile_history?: Record<string, {revision:number; data:Capability|null}[]>;
  profiles: Record<string, { revision: number; data: Capability }>;
  revision: number;
  resources_revision: number;
  event: number;
  kinds: Record<string, string>;
  labels: Record<string, string>;
  choices: Record<string, string[]>;
  defaults: Record<string, Record<string, string>>;
  shared: Record<string, { id: string; source: string }>;
  projects: Record<string, string[]>;
  allocations: Record<string, Allocation>;
  common: Required<Allocation>;
};
type Data = { projects: Project[]; items: Image[]; preferences: Preferences };
const nx = "cisco_n9kv";
const name = (data: Data, id: string) =>
  id === "*" ? "全体" : data.projects.find((p) => p.id === id)?.name || id;

export function ImageSummary({ data, item }: { data: Data; item: Image }) {
  const p = data.preferences,
    kind = p.kinds[item.id],
    rule = p.allocations[item.inspection.reference];
  const shared = p.shared[kind];
  const chosen = Object.entries(p.defaults[kind] || {})
    .filter(([k, v]) => k !== "*" && v === item.id)
    .map(([id]) => id);
  const scopes = new Set([...chosen, ...(p.projects[item.id] || [])]);
  return (
    <>
      <td>{p.labels[kind]}</td>
      <td>
        {shared?.id === item.id ? (
          <strong>
            ★ 全体{shared.source === "初回登録" ? "（自動）" : ""}
          </strong>
        ) : !scopes.size ? (
          "—"
        ) : null}
        {!!scopes.size && (
          <div>
            ★{" "}
            {Array.from(
              scopes,
              (id) => name(data, id) + (chosen.includes(id) ? "" : "（自動）"),
            ).join("、")}
          </div>
        )}
      </td>
      <td>
        {kind === nx ? (
          <>
            {rule?.cpu ?? p.common.cpu} vCPU ／{" "}
            {rule?.memory_mib ?? p.common.memory_mib} MiB
            <div>{rule ? "Image 別設定あり" : "共通設定"}</div>
          </>
        ) : (
          "—"
        )}
      </td>
    </>
  );
}

export function ImagePreferences({
  data,
  item,
  save,
  close,
  done,
}: {
  data: Data;
  item: Image;
  save: (path: string, body: object) => Promise<unknown>;
  close: () => void;
  done: () => void;
}) {
  const p = data.preferences,
    ref = item.inspection.reference;
  const original = p.kinds[item.id],
    rule = p.allocations[ref];
  const current = p.profiles?.[item.id];
  const [profile, setProfile] = useState<Capability | undefined>(current?.data);
  const [kind, setKind] = useState(original);
  const [allowed, allow] = useState(item.allowed_projects);
  const [scopes, setScopes] = useState(
    Object.entries(p.defaults[original] || {})
      .filter(([, v]) => v === item.id)
      .map(([k]) => k),
  );
  const [cpu, setCpu] = useState(String(rule?.cpu ?? "")),
    [memory, setMemory] = useState(String(rule?.memory_mib ?? ""));
  const [password, auth] = useState(""),
    [reason, explain] = useState(""),
    [busy, lock] = useState(false),
    [error, fail] = useState("");
  const all = allowed.includes("*");
  function changeAllowed(ids: string[]) {
    allow(ids);
    setScopes(scopes.filter((s) => ids.includes("*") || ids.includes(s)));
  }
  const toggle = (ids: string[], id: string) =>
    ids.includes(id) ? ids.filter((v) => v !== id) : [...ids, id];
  const invalid =
    kind === nx &&
    [cpu, memory].some(
      (v) => v !== "" && (!/^[1-9]\d*$/.test(v) || Number(v) > 2147483647),
    );
  async function submit() {
    if (busy) return;
    lock(true);
    fail("");
    auth("");
    try {
      await save("admin/clab-images/defaults", {
        revision: p.revision,
        resources_revision: p.resources_revision,
        event: p.event,
        artifact_id: item.id,
        ...(kind === nx && { capability: profile ?? {} }),
        artifact_revision: item.revision,
        kind,
        allowed_projects: allowed,
        scopes,
        allocation:
          kind === nx
            ? {
                ...(cpu ? { cpu: Number(cpu) } : {}),
                ...(memory ? { memory_mib: Number(memory) } : {}),
              }
            : {},
        current_password: password,
        reason,
      });
      done();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  return (
    <fieldset className="image-preferences" disabled={busy}>
      <legend>Image の設定　{ref}</legend>
      <p>
        新規ラボと対応する動作試験の初期値です。既存ラボは変更しません。Image
        の転送・導入も行いません。
      </p>
      <div className="composition-fields">
        <label>
          用途・機器種別
          <select
            value={kind}
            onChange={(e) => {
              setKind(e.target.value);
              setScopes([]);
            }}
          >
            {p.choices[item.id].map((k) => (
              <option key={k} value={k}>
                {p.labels[k]}
              </option>
            ))}
          </select>
        </label>
        {kind === nx && (
          <>
            <label>
              vCPU
              <input
                type="number"
                min={1}
                value={cpu}
                placeholder={"共通 " + p.common.cpu}
                onChange={(e) => setCpu(e.target.value)}
              />
            </label>
            <label>
              メモリ（MiB）
              <input
                type="number"
                min={1}
                value={memory}
                placeholder={"共通 " + p.common.memory_mib}
                onChange={(e) => setMemory(e.target.value)}
              />
            </label>
          </>
        )}
      </div>
      {kind === nx && (
        <p>
          「仮想ラボ設定」と共通の値です。空欄は共通設定を継承します。同じ TAG
          の全 Project に反映されます。
        </p>
      )}
      {kind === nx && (
        <CapabilityEditor
          value={profile}
          current={current}
          history={p.profile_history?.[item.id]}
          change={setProfile}
        />
      )}
      {invalid && (
        <Alert
          isInline
          variant="warning"
          title="vCPU とメモリは正の整数を指定してください。"
        />
      )}
      <div className="composition-fields">
        <fieldset>
          <legend>利用可能 Project</legend>
          <label>
            <input
              type="checkbox"
              checked={all}
              onChange={() => changeAllowed(all ? [] : ["*"])}
            />{" "}
            すべての Project（今後作成する Project を含む）
          </label>
          {!all &&
            data.projects.map(({ id, name }) => (
              <label key={id}>
                <input
                  type="checkbox"
                  checked={allowed.includes(id)}
                  onChange={() => changeAllowed(toggle(allowed, id))}
                />{" "}
                {name}
              </label>
            ))}
          {!allowed.length && <p>利用可能な Project を選択してください。</p>}
        </fieldset>
        <fieldset disabled={!kind}>
          <legend>この Image を既定にする</legend>
          {["*", ...data.projects.map((v) => v.id)]
            .filter((id) => all || allowed.includes(id))
            .map((id) => {
              const current = p.defaults[kind]?.[id];
              const other =
                current &&
                current !== item.id &&
                data.items.find((v) => v.id === current);
              return (
                <label key={id}>
                  <input
                    type="checkbox"
                    checked={scopes.includes(id)}
                    onChange={() => setScopes(toggle(scopes, id))}
                  />{" "}
                  {name(data, id)}
                  {other && "（現在 " + other.inspection.reference + "）"}
                </label>
              );
            })}
          <p>
            Project
            指定を優先します。指定を外すと全体の既定、次に利用可能な最初の登録を使います。
          </p>
        </fieldset>
      </div>
      {(!allowed.every((x) => item.allowed_projects.includes(x)) ||
        allowed.length !== item.allowed_projects.length ||
        kind !== original) && (
        <Alert
          isInline
          variant="warning"
          title="利用範囲や用途を変更すると対象外の既定指定は解除されます。利用許諾と変更先を確認してください。"
        />
      )}
      <div className="composition-fields">
        <label>
          変更理由
          <input
            value={reason}
            maxLength={500}
            onChange={(e) => explain(e.target.value)}
          />
        </label>
        <label>
          ログイン中の Alred 管理者のパスワード
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => auth(e.target.value)}
          />
        </label>
      </div>
      {error && <Alert isInline variant="danger" title={error} />}
      <div className="lab-actions">
        <Button
          isDisabled={
            busy || invalid || !password || !reason.trim() || !allowed.length
          }
          onClick={submit}
        >
          Image 設定を保存
        </Button>
        <Button variant="link" onClick={close}>
          キャンセル
        </Button>
      </div>
    </fieldset>
  );
}
