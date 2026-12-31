import React from "react";
import { plottedServers } from "./LabAttachment";

export type KindOptions = {
  names: Record<string, { mode: string; custom?: string }>;
  access: string;
};
export type Profile = {
  approved_image?: string;
  id: string;
  mode: string;
  proxy: string;
  exclude: string[];
  projects: string[];
  registry: string;
  mirrors: Record<string, string>;
  pull_secret: string;
  ca: string;
};
const modes: Record<string, string> = {
  direct: "直接接続",
  proxy: "Proxy 経由",
  offline: "閉域",
};
export function Profiles({
  value,
  saved,
  snapshot,
  nodeHint,
  change,
  projects,
  disabled,
}: {
  value: Profile[];
  saved?: Profile[];
  nodeHint: string;
  snapshot?: {
    image_inventory_complete: boolean;
    images: { repository: string; tag: string; repo_digests: string[] }[];
  };
  change: (v: Profile[]) => void;
  projects: { id: string; name: string }[];
  disabled: boolean;
}) {
  const inventory = snapshot?.image_inventory_complete
    ? snapshot.images
    : undefined;
  const candidates = inventory
    ? inventory
        .flatMap(({ repository, tag, repo_digests }) =>
          repo_digests
            .filter((digest) => /^sha256:[0-9a-f]{64}$/.test(digest))
            .map((digest) => ({
              tag: repository + ":" + tag,
              pin: repository + "@" + digest,
            })),
        )
        .filter(
          (row) => !nodeHint || row.tag === nodeHint || row.pin === nodeHint,
        )
    : [];
  const tagPresent = inventory?.some(
    (row) => row.repository + ":" + row.tag === nodeHint,
  );
  function imageStatus(pin?: string, matchedTag?: string) {
    if (!inventory)
      return "未確認。現在の登録に一致する完全な Image 一覧がありません。";
    if (!candidates.length) {
      if (tagPresent) return "導入済み。RepoDigest がなく、照合できません。";
      return nodeHint
        ? "対象の Node Image が一覧にありません。実行先で確認してください。"
        : "照合できる RepoDigest がありません。";
    }
    if (!pin)
      return nodeHint
        ? "導入済み。対象の digest を選択してください。"
        : "診断した Image を選ぶと digest を照合できます。";
    if (matchedTag)
      return matchedTag + " 導入済み。入力した digest と一致しています。";
    return nodeHint
      ? "対象の Node Image と入力値が一致しません。タグと digest を確認してください。"
      : "入力した repository と digest の組み合わせを確認できません。";
  }
  return (
    <fieldset id="kind-profiles" tabIndex={-1} disabled={disabled}>
      <legend>kind の Image 取得環境</legend>
      <p>
        先頭が既定です。「直接接続」を選んでも Node Image は自動取得しません。
        実行サーバーの Docker 設定は変更しません。URL
        に認証情報を含めないでください。
      </p>
      {nodeHint && (
        <p>
          ラボの Node Image　<strong>{nodeHint}</strong>
          。ラボで使う設定を開き、対象の Image と Project を確認してください。
        </p>
      )}
      {nodeHint && !value.length && <p>前回の診断　{imageStatus()}</p>}
      {!value.length && (
        <p>
          「＋ 取得環境を追加」で設定 ID と取得経路を指定し、利用する Project
          を選んでください。
        </p>
      )}
      {nodeHint && (
        <p>
          設定を変更する前に、稼働中のラボがないことを確認してください。変更後は「更新して再診断」を押し、外部管理網に予約がある場合は「管理ネットワーク」で再照合してから、ラボ一覧で配置を確認してください。
        </p>
      )}
      {value.map((p, i) => {
        const match = candidates.find((row) => row.pin === p.approved_image);
        const savedPin = saved?.find((v) => v.id === p.id)?.approved_image;
        const edit = (delta: Partial<Profile>) =>
          change(value.map((v, n) => (n === i ? { ...p, ...delta } : v)));
        const text = (
          key:
            | "id"
            | "proxy"
            | "registry"
            | "pull_secret"
            | "ca"
            | "approved_image",
          label: string,
          hint = "",
        ) => (
          <label>
            {label}
            <input
              value={p[key] ?? ""}
              placeholder={hint}
              onChange={(e) => edit({ [key]: e.target.value })}
            />
          </label>
        );
        return (
          <fieldset key={i}>
            <legend>{i === 0 ? "既定" : "候補 " + (i + 1)}</legend>
            <div className="composition-fields">
              {text("id", "設定 ID", "例　office")}
              <label>
                取得経路
                <select
                  value={p.mode}
                  onChange={(e) =>
                    edit({ mode: e.target.value, proxy: "", exclude: [] })
                  }
                >
                  {Object.entries(modes).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              {p.mode === "proxy" && (
                <>
                  {text(
                    "proxy",
                    "HTTP・HTTPS 共通 Proxy",
                    "http://proxy.example:8080",
                  )}
                  <label>
                    追加の NO_PROXY（カンマ区切り）
                    <input
                      value={p.exclude.join(",")}
                      onChange={(e) =>
                        edit({
                          exclude: e.target.value
                            ? e.target.value.split(",").map((s) => s.trim())
                            : [],
                        })
                      }
                    />
                  </label>
                </>
              )}
              {text(
                "registry",
                "Private Registry（任意）",
                "registry.example:5000",
              )}
              {text("pull_secret", "Pod 用 imagePullSecret 名（任意）")}
              {text("ca", "配備済み CA の ID（任意）")}
            </div>
            <details open={!!nodeHint || p.approved_image !== undefined}>
              <summary>
                専用実行サーバーでの kind 管理起動（実機未受入）
              </summary>
              <p>
                他のクラスタがない専用 Docker 環境で、単一 control plane
                の起動に必要な Image
                がすべて配備済みの場合に限り指定します。閉域では実行先で外部取得を遮断してください。空欄では配置までです。
              </p>
              <div className="kind-image-status" role="status">
                <p>
                  <strong>前回の診断</strong>
                  {imageStatus(p.approved_image, match?.tag)}
                </p>
                <p>
                  <strong>検証済み Node Image の登録</strong>
                  {p.approved_image
                    ? savedPin === p.approved_image
                      ? "保存済み"
                      : "未保存。配布元の digest と照合してから保存してください。"
                    : savedPin
                      ? "解除予定（未保存）。保存後は転送・配置まで利用できます。"
                      : "未指定。転送・配置まで利用できます。"}
                </p>
                {(!candidates.length || (p.approved_image && !match)) && (
                  <p>
                    実行サーバー一覧の「状態を再取得」で診断を更新できます。
                  </p>
                )}
              </div>
              {candidates.length > 0 && (
                <label>
                  診断済みの Node Image から選択
                  <select
                    style={{ width: "100%", maxWidth: "100%" }}
                    value={match?.pin ?? ""}
                    onChange={(e) => edit({ approved_image: e.target.value })}
                  >
                    <option value="" disabled>
                      対象のタグと digest を選択して下の欄に反映
                    </option>
                    {candidates.map((row) => (
                      <option value={row.pin} key={row.tag + row.pin}>
                        {row.tag} ／ {row.pin.split("@")[1]}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {text(
                "approved_image",
                "検証済み Node Image（repository@sha256）",
                "kindest/node@sha256:…",
              )}
              {p.approved_image && (
                <p>
                  照合用の全文　<code>{p.approved_image}</code>
                </p>
              )}
            </details>
            <p>
              認証用 Secret は Pod と同じ namespace に別途用意します。CA は各
              kind Node で信頼できるように事前配備してください。
            </p>
            {Object.entries(p.mirrors).map(([src, dest], j) => {
              const update = (k: string, v: string) => {
                if (k !== src && Object.hasOwn(p.mirrors, k)) return;
                edit({
                  mirrors: Object.fromEntries(
                    Object.entries(p.mirrors).map(([s, d]) =>
                      s === src ? [k, v] : [s, d],
                    ),
                  ),
                });
              };
              return (
                <div key={j} className="composition-fields">
                  <label>
                    元 Registry
                    <input
                      placeholder="docker.io"
                      value={src}
                      onChange={(e) => update(e.target.value, dest)}
                    />
                  </label>
                  <label>
                    HTTPS Mirror
                    <input
                      placeholder="mirror.example"
                      value={dest}
                      onChange={(e) => update(src, e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    onClick={() =>
                      edit({
                        mirrors: Object.fromEntries(
                          Object.entries(p.mirrors).filter(([s]) => s !== src),
                        ),
                      })
                    }
                  >
                    Mirror を外す
                  </button>
                </div>
              );
            })}
            <button
              type="button"
              disabled={Object.hasOwn(p.mirrors, "")}
              onClick={() => edit({ mirrors: { ...p.mirrors, "": "" } })}
            >
              ＋ Mirror を追加
            </button>
            <fieldset>
              <legend>利用を許可する Project（サーバーの許可範囲内）</legend>
              {[{ id: "*", name: "すべて" }, ...projects].map((v) => (
                <label key={v.id}>
                  <input
                    type="checkbox"
                    checked={p.projects.includes(v.id)}
                    onChange={(e) =>
                      edit({
                        projects: e.target.checked
                          ? v.id === "*"
                            ? ["*"]
                            : [...p.projects.filter((x) => x !== "*"), v.id]
                          : p.projects.filter((x) => x !== v.id),
                      })
                    }
                  />
                  {v.name}　
                </label>
              ))}
            </fieldset>
            {i > 0 && (
              <button
                type="button"
                onClick={() => change([p, ...value.filter((v) => v !== p)])}
              >
                既定にする
              </button>
            )}
            <button
              type="button"
              onClick={() => change(value.filter((v) => v !== p))}
            >
              この設定を外す
            </button>
          </fieldset>
        );
      })}
      <button
        type="button"
        disabled={value.length >= 16}
        onClick={() =>
          change([
            ...value,
            {
              id: "",
              mode: "direct",
              projects: [],
              proxy: "",
              exclude: [],
              registry: "",
              mirrors: {},
              pull_secret: "",
              ca: "",
            },
          ])
        }
      >
        ＋ 取得環境を追加
      </button>
    </fieldset>
  );
}

type Rows = ReturnType<typeof plottedServers>;
export function syncNames(
  rows: Rows,
  value?: KindOptions,
  previous: Rows = [],
): KindOptions | undefined {
  const names = Object.fromEntries(
    rows
      .filter((v) => v.row.cluster)
      .map(({ row: { cluster: k } }) => [
        k,
        value?.names[k] ?? {
          mode: previous.some((v) => v.row.cluster === k) ? "plain" : "project",
        },
      ]),
  );
  return Object.keys(names).length
    ? { names, access: value?.access ?? "inherit" }
    : undefined;
}
export function ClusterOptions({
  rows,
  value,
  project,
  lab,
  change,
  disabled,
}: {
  rows: Rows;
  value?: KindOptions;
  project: string;
  lab: string;
  change: (v: KindOptions) => void;
  disabled: boolean;
}) {
  const data = syncNames(rows, value, rows);
  if (!data) return null;
  const reserved = rows.filter((v) => !v.row.cluster).map((s) => s.name);
  return (
    <fieldset
      disabled={disabled}
      style={{ minWidth: 0, overflowWrap: "anywhere" }}
    >
      <legend>kind の実行名</legend>
      {!value && (
        <p>
          旧構成のクラスタ名を表示しています。管理起動するには取得設定を有効にし、追加構成を検証して再生成してください。
          <button type="button" onClick={() => change(data)}>
            この実行名で取得設定を有効にする
          </button>
        </p>
      )}
      {Object.entries(data.names).map(([key, opt]) => {
        const actual =
          opt.mode === "custom"
            ? opt.custom || ""
            : opt.mode === "plain"
              ? key
              : [project, ...(opt.mode === "lab" ? [lab] : []), key]
                  .join("-")
                  .toLowerCase();
        const update = (mode: string, custom?: string) =>
          change({
            ...data,
            names: {
              ...data.names,
              [key]:
                mode === "custom" ? { mode, custom: custom ?? key } : { mode },
            },
          });
        const members = rows
          .filter((s) => s.row.cluster === key)
          .map((s) => actual + "-" + s.row.hostname);
        const invalid =
          !/^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(actual) || actual.length > 49;
        const duplicate = [actual, ...members].some((n) =>
          reserved.includes(n),
        );
        reserved.push(actual, ...members);
        return (
          <div key={key}>
            <div className="composition-fields">
              <label>
                {key} の命名方式
                <select
                  value={opt.mode}
                  onChange={(e) => update(e.target.value)}
                >
                  <option value="project">Project 名を付与（推奨）</option>
                  <option value="lab">Project 名と Lab ID を付与</option>
                  <option value="plain">入力名をそのまま使用</option>
                  <option value="custom">任意のクラスタ名</option>
                </select>
              </label>
              {opt.mode === "custom" && (
                <label>
                  実行時のクラスタ名
                  <input
                    value={opt.custom}
                    onChange={(e) => update("custom", e.target.value)}
                  />
                </label>
              )}
            </div>
            {invalid || duplicate ? (
              <p role="alert">
                {invalid
                  ? "先頭が英字の小文字英数字とハイフンで 49 文字以内にしてください。任意名も選べます。"
                  : "実行名が重複しています。Lab ID を付けるか任意名を指定してください。"}
              </p>
            ) : (
              <>
                <strong>
                  {key} → {actual}
                </strong>
                　Context　kind-{actual}
                <p>{members.join("、")}</p>
              </>
            )}
          </div>
        );
      })}
      <small>同じ実行先にあるクラスタとの重複は起動前に確認します。</small>
    </fieldset>
  );
}
