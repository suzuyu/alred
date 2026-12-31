import React, { useEffect, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { LitePresets } from "./LabSizing";

type Values = Record<string, number>;
type Resources = {
  n9kv: Values;
  linux: Values;
  kind: Values;
  images: Record<string, Values>;
  roles: Record<string, Values>;
};
type Settings = {
  resources: Resources;
  revision: number;
  presets: Record<string, Values>;
  document: string;
};
const path = "admin/lab-resources";

export function LabResources({
  request,
}: {
  request: (
    path: string,
    body?: object,
    revision?: number,
  ) => Promise<Settings>;
}) {
  const [saved, setSaved] = useState<Settings | null>(null);
  const [config, setConfig] = useState<Resources | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, inform] = useState("");
  const [error, report] = useState("");
  const [document, write] = useState("");
  const [tag, setTag] = useState("");
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  function load(data: Settings) {
    setSaved(data);
    setConfig(data.resources);
    write(data.document);
  }
  async function run(operation: () => Promise<void>) {
    inform("");
    report("");
    setBusy(true);
    try {
      await operation();
    } catch (e) {
      report((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function reload() {
    setPassword("");
    setReason("");
    return run(async () => load(await request(path)));
  }
  useEffect(() => {
    void reload();
  }, []);
  function update(name: "n9kv" | "linux" | "kind", values: Values) {
    if (config) {
      setConfig({ ...config, [name]: { ...config[name], ...values } });
      inform("");
      report("");
    }
  }
  function editImage(ref: string, key: string, value: string) {
    if (!config) return;
    const images = { ...config.images },
      rule = { ...images[ref] };
    if (value) rule[key] = Number(value);
    else delete rule[key];
    images[ref] = rule;
    setConfig({ ...config, images });
    inform("");
    report("");
  }
  const changed = JSON.stringify(config) !== JSON.stringify(saved?.resources);
  const invalid =
    config &&
    (Object.values(config.images).some(
      (rule) =>
        !Object.keys(rule).length ||
        Object.values(rule).some(
          (n) => !Number.isInteger(n) || n < 1 || n > 2147483647,
        ),
    ) ||
      (["n9kv", "linux", "kind"] as const).some((name) =>
        Object.values(config[name]).some(
          (n) => !Number.isInteger(n) || n < 1 || n > 2147483647,
        ),
      ));
  return (
    <section className="lab-sizing">
      <Title headingLevel="h1">仮想ラボ設定</Title>
      <p>
        共通設定は資料選択時の概算と新規ラボの生成条件に反映します。既存ラボは公開時の割当を引き継ぎます。ラボごとの変更は「生成条件」で行えます。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      <div className="lab-actions">
        <Button variant="link" isDisabled={busy} onClick={reload}>
          保存値を再取得
        </Button>
        {saved && (
          <a
            download="lab-resources.yaml"
            href={
              "data:text/yaml;charset=utf-8," +
              encodeURIComponent(saved.document)
            }
          >
            保存済み設定を YAML で取得
          </a>
        )}
      </div>
      {saved && config && (
        <fieldset disabled={busy} className="lab-allocations lab-sizing">
          {(["n9kv", "linux", "kind"] as const).map((name) => (
            <div key={name}>
              <h3>
                {
                  {
                    n9kv: "N9Kv（1 台）",
                    linux: "Linux（1 台）",
                    kind: "kind（1 ノード）",
                  }[name]
                }
              </h3>
              <div className="lab-actions">
                {Object.entries({
                  cpu: "vCPU",
                  memory_mib: "メモリ (MiB)",
                  disk_gib: "ディスク (GiB)",
                }).map(([k, label]) => (
                  <label key={k}>
                    {label}
                    <input
                      aria-label={name + " " + label}
                      type="number"
                      step={1}
                      min={1}
                      max={2147483647}
                      value={config[name][k] || ""}
                      onChange={(e) =>
                        update(name, { [k]: Number(e.target.value) })
                      }
                    />
                  </label>
                ))}
              </div>
              {name === "n9kv" && (
                <LitePresets
                  presets={saved.presets}
                  current={config.n9kv}
                  apply={(v) => update(name, v)}
                  disabled={busy}
                />
              )}
            </div>
          ))}
          <p>
            N9Kv の CPU・メモリを生成時に適用します。ディスク、Linux、kind
            は見積もり専用です。
          </p>
          <h3>Image 別の割り当て</h3>
          <p>
            新規ラボと N9Kv 動作試験に使用します。vCPU
            とメモリの片方を空欄にすると、その項目に共通設定を使います。
          </p>
          {Object.entries(config.images).map(([ref, rule]) => (
            <div key={ref} className="lab-actions">
              <code>{ref}</code>
              {Object.entries({ cpu: "vCPU", memory_mib: "メモリ (MiB)" }).map(
                ([key, label]) => (
                  <label key={key}>
                    {label}
                    <input
                      aria-label={ref + " " + label}
                      type="number"
                      min={1}
                      step={1}
                      value={rule[key] ?? ""}
                      placeholder={String(config.n9kv[key])}
                      onChange={(e) => editImage(ref, key, e.target.value)}
                    />
                  </label>
                ),
              )}
              <Button
                variant="link"
                onClick={() => {
                  const images = { ...config.images };
                  delete images[ref];
                  setConfig({ ...config, images });
                  inform("");
                }}
              >
                この設定を削除
              </Button>
            </div>
          ))}
          <div className="lab-actions">
            <label>
              Image 名（repository:tag）
              <input
                value={tag}
                maxLength={512}
                onChange={(e) => setTag(e.target.value)}
              />
            </label>
            <Button
              variant="secondary"
              isDisabled={
                !tag.trim() ||
                tag.trim() in config.images ||
                Object.keys(config.images).length >= 128
              }
              onClick={() => {
                editImage(tag.trim(), "cpu", "");
                setTag("");
              }}
            >
              割り当てを追加
            </Button>
          </div>
          {invalid && (
            <Alert
              isInline
              variant="warning"
              title="1 ～ 2147483647 の整数を入力してください。Image 別設定は各行に最低 1 項目が必要です。"
            />
          )}
          <details>
            <summary>
              Image・ロール別の設定と YAML 取込（Image{" "}
              {Object.keys(config.images).length} 件、ロール{" "}
              {Object.keys(config.roles).length} 件）
            </summary>
            <p>
              全利用者に開示できる名前だけを入力してください。例　
              <code>{"roles: {leaf: {cpu: 4}}"}</code>。下の YAML
              を読み込むと編集中の全項目が置き換わります。省略した項目は初期値に戻ります。
            </p>
            <textarea
              aria-label="取込用 YAML"
              rows={12}
              style={{ width: "100%" }}
              value={document}
              onChange={(e) => write(e.target.value)}
            />
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() =>
                run(async () => {
                  const v = await request(path + "/preview", { document });
                  setConfig(v.resources);
                  write(v.document);
                  inform(
                    "YAML を読み込みました。内容を確認して保存してください。",
                  );
                })
              }
            >
              YAML を読み込む
            </Button>
          </details>
          {(Object.keys(config.images).length > 0 ||
            Object.keys(config.roles).length > 0) && (
            <pre style={{ whiteSpace: "pre-wrap" }}>
              {JSON.stringify(
                { images: config.images, roles: config.roles },
                null,
                2,
              )}
            </pre>
          )}
          <div className="lab-actions">
            <label>
              変更理由
              <input
                value={reason}
                maxLength={500}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <label>
              現在のパスワード
              <input
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
            <Button
              isDisabled={
                busy || !!invalid || !changed || !reason.trim() || !password
              }
              onClick={() =>
                run(async () => {
                  setPassword("");
                  load(
                    await request(
                      path,
                      {
                        revision: saved.revision,
                        document: JSON.stringify({ resources: config }),
                        current_password: password,
                        reason,
                      },
                      saved.revision,
                    ),
                  );
                  setReason("");
                  inform("仮想ラボ設定を保存しました。");
                })
              }
            >
              仮想ラボ設定を保存
            </Button>
          </div>
        </fieldset>
      )}
    </section>
  );
}
