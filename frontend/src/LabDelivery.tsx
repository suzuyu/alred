import React, { useEffect, useState } from "react";
import { ConfigDiff } from "./ConfigDiff";
import { LabConfigChanges, type PlanView } from "./LabReview";
import { GeneratedDiagram } from "./LabSizing";
import { useLabNavigation } from "./LabNavigation";

export type Delivery = {
  mode: "post_boot" | "startup";
  include_admin: boolean;
  change_login: boolean;
};
export const postBoot: Delivery = {
  mode: "post_boot",
  include_admin: false,
  change_login: false,
};
export const legacyDelivery: Delivery = { ...postBoot, mode: "startup" };

export function DeliveryOptions({
  value,
  change,
  disabled,
  external,
}: {
  value: Delivery;
  change: (v: Delivery) => void;
  disabled: boolean;
  external: boolean;
}) {
  const startup = value.mode === "startup";
  return (
    <fieldset className="lab-delivery" disabled={disabled}>
      <legend>N9Kv の Config 投入方式</legend>
      <label>
        <input
          type="radio"
          name="lab-delivery"
          checked={!startup}
          onChange={() =>
            change({ ...value, mode: "post_boot", include_admin: false })
          }
        />{" "}
        起動後に Alred CLI で投入（推奨）
      </label>
      <label>
        <input
          type="radio"
          name="lab-delivery"
          checked={startup}
          onChange={() =>
            change({ ...value, mode: "startup", include_admin: true })
          }
        />{" "}
        起動時に startup-config を読み込む
      </label>
      <p>
        {startup
          ? "Containerlab が機器別の Config を読み込みます。起動後は再投入せず、反映を確認します。"
          : "変換 Config を一緒に転送します。起動後に実行先で ④ の CLI を実行し、投入と反映確認を行います。"}
      </p>
      <strong>初期ログイン</strong>
      {!startup && (
        <p>
          標準の N9Kv Image の初期ユーザー admin
          を利用します。通常は入力不要です。
        </p>
      )}
      {startup && (
        <label>
          <input
            type="checkbox"
            checked={value.include_admin}
            onChange={(e) =>
              change({ ...value, include_admin: e.target.checked })
            }
          />{" "}
          初期ユーザーを Config に明記する（標準 Image
          の公開既定値を配布ファイルに含める）
        </label>
      )}
      {startup && !value.include_admin && (
        <p role="alert">
          起動時に管理ユーザーが作成されず、ログインできない可能性があります。別の管理ユーザーでログインできる場合だけチェックを外してください。
        </p>
      )}
      {value.include_admin && (
        <p role="alert">
          全 N9Kv の起動時 Config に admin /
          admin（network-admin）を平文で追加します。独自の初期認証を使う Image
          では選択しないでください。
        </p>
      )}
      <label>
        <input
          type="checkbox"
          checked={value.change_login}
          onChange={(e) => change({ ...value, change_login: e.target.checked })}
        />{" "}
        反映確認後に管理ユーザーを設定する
      </label>
      {value.change_login && (
        <p>
          ④ の CLI 実行時にユーザー名と新しいパスワードを入力します。admin
          を指定するとパスワードを変更し、別名ならそのユーザーに管理権限を設定します。既存の
          admin は残ります。
        </p>
      )}
      {external && (
        <p role="alert">
          外部接続では初期認証でログインできる間も管理 IP
          に到達できます。起動前に接続元を制限してください。
        </p>
      )}
    </fieldset>
  );
}

type KindConfig = {
  cluster: string;
  path: string;
  text: string;
  sha256: string;
  diff: string | null;
};
type Reply = {
  kind_configs: KindConfig[];
  script_diff: string | null;
  init_script: { text: string; sha256: string; legacy: boolean } | null;
  text: string;
  diff: string | null;
  generation_id: string;
  previous: string | null;
  delivery: Delivery;
  sha256: string;
  cli: string;
};
function YamlText({ text, path }: { text: string; path: string }) {
  const [page, set] = useState(0);
  const lines = React.useMemo(() => text.trimEnd().split("\n"), [text]);
  const size = 500;
  return (
    <>
      {lines.length > size && (
        <div className="lab-review-tabs">
          <button type="button" disabled={!page} onClick={() => set(page - 1)}>
            前のページ
          </button>
          {page * size + 1}～{Math.min(lines.length, (page + 1) * size)} /{" "}
          {lines.length} 行
          <button
            type="button"
            disabled={(page + 1) * size >= lines.length}
            onClick={() => set(page + 1)}
          >
            次のページ
          </button>
        </div>
      )}
      <pre
        tabIndex={0}
        className="lab-yaml"
        aria-label={"生成した " + path}
        key={page}
      >
        {lines.slice(page * size, (page + 1) * size).map((line, index) => {
          const key = line.match(/^\s*(?:- )?[\w.\/-]+:(?= |$)/)?.[0] || "";
          return (
            <span key={index} data-line={page * size + index + 1}>
              <span>
                <b>{key}</b>
                {line.slice(key.length)}
                {"\n"}
              </span>
            </span>
          );
        })}
      </pre>
    </>
  );
}

type ViewProps = { plan: PlanView; script?: boolean; kind?: boolean };

export function Topology(props: ViewProps) {
  const { plan, kind, script } = props;
  return <LoadTopology key={[plan.base, plan.plan_id, plan.generation_id, kind, script].join(":")} {...props} />;
}

function LoadTopology({ plan, script = false, kind = false }: ViewProps) {
  const label = script ? "初期化スクリプト" : kind ? "kind YAML" : "YAML";
  const [selected, select] = useState("");
  const [data, show] = useState<Reply>();
  const [retry, again] = useState(0);
  const [error, fail] = useState("");
  useEffect(() => {
    let live = true;
    const { plan_id, generation_id } = plan;
    fail("");
    show(undefined);
    plan
      .request(
        plan.base +
          "/lab-generated-topology?" +
          new URLSearchParams({ plan_id, generation_id, ...(kind && { include_kind: "true" }) }),
      )
      .then((v: Reply) => {
        if (
          v.generation_id !== generation_id ||
          !v.text ||
          (kind && (!Array.isArray(v.kind_configs) || v.kind_configs.some(
            (file) => !file.cluster || !file.path || !file.text || !file.sha256 ||
              (file.diff !== null && typeof file.diff !== "string"),
          ))) ||
          !(v.previous ? typeof v.diff === "string" : v.diff === null)
        )
          throw Error("生成計画を選び直してください。");
        if (live) show(v);
      })
      .catch((e) => {
        if (live) fail(e.message);
      });
    return () => {
      live = false;
    };
  }, [plan.base, plan.plan_id, plan.generation_id, retry]);
  if (!data)
    return error ? (
      <p role="alert">
        {error}{" "}
        <button type="button" onClick={() => again(retry + 1)}>
          {label} を再取得
        </button>
      </p>
    ) : (
      <p role="status">生成した {label} を確認中…</p>
    );
  if (!kind) return <FileViewer data={data} script={script} label={label} />;
  const files = data.kind_configs;
  if (!files.length) return <p role="status">この生成世代には kind クラスタがありません。</p>;
  const config = files.find((file) => file.path === selected) ?? files[0];
  return (
    <section className="lab-delivery" aria-label="kind YAML">
      {files.length > 1 ? (
        <label>クラスタ　
          <select style={{maxWidth: "100%"}} value={config.path} onChange={(e) => select(e.target.value)}>
            {files.map((file) => <option key={file.path} value={file.path}>{file.cluster}</option>)}
          </select>
        </label>
      ) : <strong>クラスタ　{config.cluster}</strong>}
      <FileViewer key={config.path} data={data} config={config} label={label} />
    </section>
  );
}

function FileViewer({ data, script, config, label }: {
  data: Reply; script?: boolean; config?: KindConfig; label: string;
}) {
  const [message, say] = useState("");
  const [diff, compare] = useState(false);
  const startup = data.delivery.mode === "startup";
  const path = config?.path ?? "topology.clab.yaml";
  const yaml = config ?? data;
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      say(label + " をコピーしました。");
    } catch {
      say("コピーできませんでした。ダウンロードをご利用ください。");
    }
  }
  function download(text: string) {
    const a = document.createElement("a");
    const url = URL.createObjectURL(
      new Blob([text], { type: script ? "text/plain" : "application/yaml" }),
    );
    a.href = url;
    a.download = script ? "init-bond-singlevlan-route.sh" : path.split("/").pop()!;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  if (script) {
    const file = data.init_script;
    if (file === null) return <p>この世代には初期化スクリプトを使う Linux サーバー・kind ノードがありません。</p>;
    if (!file?.text || !file.sha256) return <p role="alert">スクリプトを確認できません。生成計画を選び直してください。</p>;
    return (
      <section aria-label="生成した初期化スクリプト" className="lab-delivery">
        <strong>init-bond-singlevlan-route.sh</strong>
        <p>Linux と kind 共通の起動処理です。配布先の .alred/linux をコンテナ内の /scripts で参照します。
          各ノードの経路は「Containerlab YAML」の SET_DEFAULT_ROUTE で確認できます。</p>
        {file.legacy && <p role="alert">旧版です。kind または IPv6 単独の場合は追加構成を再生成してください。</p>}
        <small>生成ファイルの SHA-256　{file.sha256}</small>
        <div className="lab-review-tabs">
          {typeof data.script_diff === "string" && <>
            <button type="button" aria-pressed={!diff} onClick={() => compare(false)}>全文表示</button>
            <button type="button" aria-pressed={diff} onClick={() => compare(true)}>前回との差分</button>
          </>}
          <button type="button" onClick={() => copy(file.text)}>全文をコピー</button>
          <button type="button" onClick={() => download(file.text)}>スクリプトをダウンロード</button>
        </div>
        {message && <span role="status">{message}</span>}
        {diff && data.script_diff !== null ? (
          <ConfigDiff diff={data.script_diff} leftLabel="前回の公開スクリプト" rightLabel="今回の生成スクリプト"
            shortLabels={["前回", "今回"]} emptyMessage="前回と今回の初期化スクリプトは同じです。" />
        ) : <pre tabIndex={0} className="lab-script">{file.text}</pre>}
      </section>
    );
  }
  const preview = (
    <>
      {config ? (
        <>
          <strong>{path}</strong>
          <p>確認用に hostPath を ./.alred/linux と表示しています。転送時に実行先の絶対パスと
            Mirror 設定が反映されます。起動には転送したファイルを使ってください。</p>
        </>
      ) : (
        <strong>topology.clab.yaml　／　{startup ? "起動時に読み込み" : "起動後に投入"}</strong>
      )}
      <small>{config ? "確認用 YAML" : "生成ファイル"}の SHA-256　{yaml.sha256}</small>
      <div className="lab-review-tabs">
        <button
          type="button"
          aria-pressed={!diff}
          onClick={() => compare(false)}
        >
          全文表示
        </button>
        {yaml.diff !== null ? (
          <button
            type="button"
            aria-pressed={diff}
            onClick={() => compare(true)}
          >
            前回との差分
          </button>
        ) : (
          <span>{data.previous ? "前回の公開世代に同じパスのファイルがありません。" : "初回生成のため比較元はありません。"}</span>
        )}
        <button type="button" onClick={() => copy(yaml.text)}>
          YAML 全文をコピー
        </button>
        <button type="button" onClick={() => download(yaml.text)}>
          YAML をダウンロード
        </button>
      </div>
      {message && <span role="status">{message}</span>}
      {diff && yaml.diff !== null ? (
        <ConfigDiff
          diff={yaml.diff}
          leftLabel="前回の公開 YAML"
          rightLabel="今回の生成 YAML"
          shortLabels={["前回", "今回"]}
          emptyMessage="前回と今回の生成 YAML は同じです。"
        />
      ) : (
        <YamlText text={yaml.text} path={path} />
      )}
    </>
  );
  if (config) return preview;
  return (
    <section aria-label="生成 YAML と投入手順" className="lab-delivery">
      {preview}
      <h3>{startup ? "起動後に反映を確認" : "起動後に投入して反映を確認"}</h3>
      <p>
        ラボを起動後、Alred CLI
        を利用できる実行サーバーで、対象の転送先ディレクトリに移動して実行します。管理対象の
        N9Kv だけを確認します。
        {startup
          ? "変換 Config は再送しません。"
          : "投入前に対象を確認してください。"}
        {data.delivery.change_login &&
          "確認後に管理ユーザー名と新しいパスワードを尋ねます。"}{" "}
        自動保存は行いません。共有 runtime 設定のある環境ではこの CLI
        は実行できません。
      </p>
      {data.cli ? (
        <pre tabIndex={0}>{data.cli}</pre>
      ) : (
        <p>対象を特定できません。管理対象機器を確認してください。</p>
      )}
    </section>
  );
}

export function GenerationReview({
  data,
  request,
  base,
  children,
}: {
  data: any;
  request: PlanView["request"];
  base: string;
  children: React.ReactNode;
}) {
  const [tab, select] = useState("変更サマリー");
  const { admin, openServerSetting } = useLabNavigation();
  const plan = {
    plan_id: data.plan_id,
    generation_id: data.generation_id,
    base,
    request,
  };
  return (
    <section className="lab-generation-review" aria-label="生成内容の確認">
      {data.management_policy && <p style={{overflowWrap:"anywhere"}}>
        external-access: {String(data.management_policy.enabled)}　
        設定元　{data.management_policy.server} ／ {data.management_policy.network} ／ revision {data.management_policy.revision}
        {data.management_policy.legacy && "（旧登録・未設定のためオフ）"}
        <br/>変更する場合は「Containerlab 実行サーバー」の「管理ネットワーク」で自動許可を変更し、再生成してください。
        {admin && openServerSetting && (
          <button type="button" onClick={() => openServerSetting(data.management_policy.server, "network")}>
            管理ネットワークを確認
          </button>
        )}
      </p>}
      <div className="lab-review-tabs">
        {[
          "変更サマリー",
          "生成結果の構成図を表示",
          "Containerlab YAML",
          "kind YAML",
          "変換 Config",
          "初期化スクリプト",
        ].map((t) => (
          <button
            key={t}
            type="button"
            aria-pressed={tab === t}
            onClick={() => select(t)}
          >
            {t}
          </button>
        ))}
      </div>
      {tab === "変更サマリー" && (
        <>
          <p>
            ラボの起動後は「Containerlab YAML」を開き、末尾の CLI で N9Kv の
            Config を確認してください。起動時に読み込まない場合は、この CLI
            で投入します。
          </p>
          {children}
        </>
      )}
      {tab === "生成結果の構成図を表示" && (
        <GeneratedDiagram auto request={request} base={base} data={data} />
      )}
      {tab === "Containerlab YAML" && <Topology plan={plan} />}
      {tab === "kind YAML" && <Topology plan={plan} kind />}
      {tab === "初期化スクリプト" && <Topology plan={plan} script />}
      {tab === "変換 Config" && (
        <LabConfigChanges
          plan={plan}
          configs={data.diff.configs}
          hasPrevious={!!data.diff.before}
        />
      )}
    </section>
  );
}
