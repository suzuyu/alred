import React, { useState } from "react";
import { Alert, Title } from "@patternfly/react-core";

type Variables = Record<string, unknown>;
export type FeatureOwner = {
  features?: string[];
  values?: Variables;
  pair?: string;
};
export type Template = {
  id: string;
  revision: number;
  renderer: string;
  platform: string;
  os_version: string;
  retired?: boolean;
  requires?: string[];
  excludes?: string[];
  defaults?: Variables;
  order?: number;
};
export type Library = {
  templates?: Template[];
  parameters?: Variables;
  pools?: Variables;
  reserved?: string[];
  assignments?: Variables;
};
const token = (t: Template) => t.id + "@" + t.revision;
const functions: Record<string, string[]> = {
  basic: [],
  ospf: ["router_id"],
  evpn: ["asn", "router_id"],
  vtep: ["loopback"],
  vpc: ["domain"],
  ebgp: ["asn", "external_peer", "remote_as"],
  "rr-evpn": ["asn", "evpn_peer"],
  "rr-underlay": ["asn", "underlay_peer"],
  trunk: ["vlan"],
  p2p: ["subnet"],
  lacp: ["vlan"],
};
const builtin = Object.keys(functions).map((renderer) => ({
  id: renderer,
  revision: 1,
  renderer,
  platform: "cisco_n9kv",
  os_version: "10.6(4)",
}));
builtin.push({
  id: "eos-trunk",
  revision: 1,
  renderer: "trunk",
  platform: "arista_ceos",
  os_version: "4.32.1F",
});
const initial = JSON.stringify({ templates: builtin }, null, 2);
type Request = (path: string, body?: object, revision?: number) => Promise<any>;
export function TemplateAdmin({ request }: { request: Request }) {
  const [rev, set] = useState(-1),
    [body, edit] = useState(""),
    [reason, explain] = useState(""),
    [password, confirm] = useState(""),
    [busy, lock] = useState(false),
    [error, report] = useState(""),
    [notice, say] = useState("");
  async function run(write = false) {
    lock(true);
    report("");
    say("");
    try {
      const v = await request(
        "admin/lab-config-templates",
        write
          ? {
              revision: rev,
              document: body,
              reason,
              current_password: password,
            }
          : undefined,
        write ? rev : undefined,
      );
      set(v.revision);
      edit(JSON.stringify({ templates: v.templates }, null, 2));
      if (write)
        say("共通テンプレートを登録しました。既存のラボは固定版を維持します。");
      explain("");
    } catch (e) {
      report((e as Error).message);
    } finally {
      confirm("");
      lock(false);
    }
  }
  React.useEffect(() => {
    void run();
  }, []);
  return (
    <section className="lab-sizing">
      <Title headingLevel="h1">機器 Config テンプレート</Title>
      <p>
        ラボ作成者が複製できる共通定義です。更新時は対象の行を複製して revision
        を増やします。廃止する版は retired を true
        にします。機器の認証情報は入力しないでください。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      <fieldset disabled={busy}>
        <button type="button" onClick={() => run()}>
          保存値を再取得
        </button>
        <button
          type="button"
          disabled={rev !== 0}
          onClick={() => edit(initial)}
        >
          標準の機能一覧を入力
        </button>
        <label>
          共通定義（JSON または YAML）
          <textarea
            rows={16}
            style={{ width: "100%" }}
            value={body}
            onChange={(e) => edit(e.target.value)}
          />
        </label>
        <div className="lab-actions">
          <label>
            変更理由
            <input value={reason} onChange={(e) => explain(e.target.value)} />
          </label>
          <label>
            現在のパスワード
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => confirm(e.target.value)}
            />
          </label>
          <button
            type="button"
            disabled={!reason.trim() || !password || rev < 0}
            onClick={() => run(true)}
          >
            共通定義を登録
          </button>
        </div>
      </fieldset>
    </section>
  );
}
function JsonEditor({
  name,
  value,
  change,
}: {
  name: string;
  value: unknown;
  change: (v: any) => void;
}) {
  const [draft, write] = useState<string | null>(null),
    [error, report] = useState("");
  return (
    <>
      <label>
        {name}
        <textarea
          rows={5}
          value={draft ?? JSON.stringify(value, null, 2)}
          onChange={(e) => write(e.target.value)}
        />
      </label>
      <button
        type="button"
        disabled={draft === null}
        onClick={() => {
          try {
            const v = JSON.parse(draft!);
            change(v);
            write(null);
            report("");
          } catch {
            report("JSON のキーと型を確認してください。");
          }
        }}
      >
        入力を反映
      </button>
      {draft !== null && <span>未反映の入力があります。</span>}
      {error && <p role="alert">{error}</p>}
    </>
  );
}
export function LibraryEditor({
  value,
  shared,
  change,
}: {
  value: Library;
  shared: Template[];
  change: (v: Library) => void;
}) {
  const [error, report] = useState("");
  const items = value.templates || [];
  function include(rows: Template[]) {
    const next = [...items];
    for (const row of rows) {
      const before = next.find((t) => token(t) === token(row));
      if (!before) next.push(row);
      else if (
        before.renderer !== row.renderer ||
        before.os_version !== row.os_version ||
        before.platform !== row.platform
      ) {
        report(token(row) + " は別の定義です。既存版を保持しました。");
        return;
      }
    }
    change({ templates: next });
    report("");
  }
  return (
    <details>
      <summary>機能テンプレートと割当規則（{items.length} 版）</summary>
      <p>
        機器または結線で使用する機能を登録します。複製済みの同じ ID
        と版は保持します。
      </p>
      <div className="composition-tools">
        <button type="button" onClick={() => include(builtin)}>
          標準機能をラボに登録
        </button>
        <button
          type="button"
          disabled={!shared.length}
          onClick={() => include(shared.filter((t) => !t.retired))}
        >
          共通定義をラボに複製
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      <p>
        既存の版を残し、新しい ID または版を追加します。廃止する版は retired を
        true にします。
      </p>
      <JsonEditor
        name="ラボ用テンプレート（JSON）"
        value={items}
        change={(templates) => {
          if (
            !Array.isArray(templates) ||
            !templates.every(
              (t) =>
                typeof t?.id === "string" &&
                typeof t.renderer === "string" &&
                Number.isInteger(t.revision) &&
                Object.keys(functions).includes(t.renderer),
            )
          )
            throw Error();
          change({ templates });
        }}
      />
      <p>
        変数の入力例　
        <code>
          {
            '{"parameters":{"asn":65001},"pools":{"ids":["203.0.113.1","203.0.113.2"]},"reserved":[]}'
          }
        </code>
      </p>
      <JsonEditor
        name="変数・プール・除外（JSON）"
        value={{
          parameters: value.parameters || {},
          pools: value.pools || {},
          reserved: value.reserved || [],
        }}
        change={(v) => {
          if (
            !v ||
            typeof v !== "object" ||
            Object.keys(v).some(
              (k) => !["parameters", "pools", "reserved"].includes(k),
            )
          )
            throw Error();
          change({
            parameters: v.parameters || {},
            pools: v.pools || {},
            reserved: v.reserved || [],
          });
        }}
      />
    </details>
  );
}
export function FeatureChoice({
  item,
  library,
  change,
  scope = "node",
  profile,
}: {
  item: FeatureOwner;
  library: Library;
  change: (v: FeatureOwner) => void;
  scope?: string;
  profile?: FeatureOwner;
}) {
  const choices = (library.templates || []).filter((t) =>
    scope === "node"
      ? !["trunk", "lacp", "p2p"].includes(t.renderer)
      : scope === t.renderer,
  );
  const selected = item.features ?? profile?.features ?? [];
  const names = Array.from(
    new Set(
      choices
        .filter((t) => selected.includes(token(t)))
        .flatMap((t) => functions[t.renderer] || []),
    ),
  );
  return (
    <fieldset>
      <legend>生成する機能</legend>
      {!choices.length && (
        <p>「機能テンプレートと割当規則」で機能を登録してください。</p>
      )}
      <div className="composition-tools">
        {choices
          .filter((t) => !t.retired || selected.includes(token(t)))
          .map((t) => {
            const key = token(t);
            return (
              <label key={key}>
                <input
                  type="checkbox"
                  checked={selected.includes(key)}
                  onChange={(e) => {
                    const features = e.target.checked
                      ? [...selected, key]
                      : selected.filter((f) => f !== key);
                    const active = choices.filter((v) =>
                      features.includes(token(v)),
                    );
                    const keep = new Set(
                      active.flatMap((v) => functions[v.renderer] || []),
                    );
                    change({
                      features,
                      values: Object.fromEntries(
                        Object.entries(item.values || {}).filter(([k]) =>
                          keep.has(k),
                        ),
                      ),
                      pair: keep.has("domain") ? item.pair : undefined,
                    });
                  }}
                />
                {key}（{t.os_version}）{t.retired ? " 廃止" : ""}
              </label>
            );
          })}
      </div>
      {profile?.features && (
        <button
          type="button"
          onClick={() => change({ features: undefined, values: undefined })}
        >
          プロファイルの選択に戻す
        </button>
      )}
      {!!names.length && (
        <p>
          値を直接入力するか、参照は $変数名、採番は @プール名を入力します。
        </p>
      )}
      <div className="composition-fields">
        {names.map((k) => {
          const v: any = item.values?.[k];
          return (
            <label key={k}>
              {k}
              <input
                value={
                  v?.pool ? "@" + v.pool : v?.ref ? "$" + v.ref : (v ?? "")
                }
                placeholder={
                  JSON.stringify(profile?.values?.[k]) || "個別値または既定値"
                }
                onChange={(e) => {
                  const s = e.target.value,
                    values = { ...item.values };
                  if (!s) delete values[k];
                  else
                    values[k] = s.startsWith("@")
                      ? { pool: s.slice(1) }
                      : s.startsWith("$")
                        ? { ref: s.slice(1) }
                        : /^\d+$/.test(s)
                          ? Number(s)
                          : s;
                  change({ values });
                }}
              />
            </label>
          );
        })}
        {names.includes("domain") && (
          <label>
            vPC ペア ID
            <input
              value={item.pair || ""}
              onChange={(e) => change({ pair: e.target.value || undefined })}
            />
          </label>
        )}
      </div>
    </fieldset>
  );
}
export function FeatureSummary({ data }: { data: any }) {
  if (!data.settings) return null;
  return (
    <section>
      <h4>機能設定と割当の差分</h4>
      {!!data.unconfigured?.length && (
        <p>結線のみ（設定なし） {data.unconfigured.join("、")}</p>
      )}
      <p>生成した設定は稼働未確認です。正常性の判定には収集が必要です。</p>
      {Object.entries(data.feature_evidence).map(([h, row]: [string, any]) => (
        <details key={h}>
          <summary>{h} の期待と生成結果</summary>
          <pre>
            {JSON.stringify(
              { 期待: row.desired, 生成: row.generated },
              null,
              2,
            )}
          </pre>
        </details>
      ))}
      <details open>
        <summary>固定版・割当と変更前後</summary>
        <pre>
          {JSON.stringify(
            {
              割当: data.address_assignments,
              変更: data.assignment_changes,
              版と変数: data.settings,
            },
            null,
            2,
          )}
        </pre>
      </details>
      <details>
        <summary>両端の設定と機器別の追加行</summary>
        {data.interfaces.map((v: any, i: number) => (
          <p key={i}>
            {v.owner} · {v.host} {v.interface}　
            {v.changed
              ? (v.before.join(" / ") || "未設定") +
                " → " +
                (v.after.join(" / ") || "削除")
              : "変更なし"}
          </p>
        ))}
        {Object.entries(data.config_changes).map(([h, row]: [string, any]) => (
          <div key={h}>
            <strong>{h}</strong>
            <pre>{row.added.join("\n")}</pre>
          </div>
        ))}
      </details>
    </section>
  );
}
