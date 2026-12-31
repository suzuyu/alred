import React, { useRef, useState } from "react";
import { Button } from "@patternfly/react-core";

export function shortId(id: string, others: string[] = []) {
  if (!id) return "未記録";
  let n = 8;
  while (
    n < id.length &&
    others.some((v) => v !== id && v.startsWith(id.slice(0, n)))
  )
    n++;
  return id.length <= n ? id : id.slice(0, n) + "…";
}

export function KindReview({ review }: { review: any }) {
  if (!review) return null;
  return (
    <section aria-label="kind の起動条件" style={{ overflowWrap: "anywhere" }}>
      <strong>kind の起動条件 ／ {review.managed_candidate?"起動前に専用環境を確認":"配置まで"}</strong>
      {Object.entries<any>(review.clusters).map(([name, row]) => (
        <p key={name}>
          {name}（{row.members.length} 台）　{row.members.join("、")}
          <br />
          ノード用 Image　{row.image || "未指定"} ／ 起動指示から {row.delay}{" "}
          秒後に開始予定
        </p>
      ))}
      <p>
        構成全体の必要量　{review.resources.cpu} vCPU ／{" "}
        {review.resources.memory_mib} MiB ／ Docker{" "}
        {Math.ceil(review.resources.docker_bytes / 2 ** 30)} GiB
      </p>
      <p>
        固定管理 IP は {review.fixed_management} 台分です。kind
        のメンバーは予約対象外です。
      </p>
      <details>
        <summary>起動順と未確認の項目</summary>
        {Object.entries<number>(review.n9kv_delays)
          .sort((a, b) => a[1] - b[1])
          .map(([n, delay]) => (
            <div key={n}>
              {delay} 秒後　{n}
            </div>
          ))}
        <p>
          未確認　コンテナの起動、全 Node の Ready、必須
          Pod、機器の設定反映と経路、Linux と kind 間の疎通、撤去後の残留資源
        </p>
      </details>
      {review.managed_candidate?<p>取得設定　{review.access}　単一クラスタ専用です。起動前に既存資源と Node Image を照合します。実機未受入です。</p>:<p>
        転送時に Image は取得しません。起動条件は対象の転送記録で確認してください。
      </p>}
    </section>
  );
}

export function LabPlacement({
  data,
  projectName,
  server,
  project,
  limited,
  peers,
}: {
  data: any;
  projectName: string;
  server: string;
  project: string;
  limited: boolean;
  peers: string[];
}) {
  const ctx = data.request ?? data.context;
  const details = useRef<HTMLDetailsElement>(null);
  const [message, notify] = useState("");
  if (!ctx) return null;
  const placed = data.phase === "COMPLETED";
  const run = placed
    ? data.execution_prepared
      ? data.execution_directory
      : null
    : ctx.execution_directory;
  const paths = [
    ["実行用フォルダー", run, "実行用パスをコピー"],
    ["配布物の保管先", data.directory, "保管先パスをコピー"],
  ].filter(([, value]) => value);
  async function copy(label: string, path: string, index: number) {
    try {
      await navigator.clipboard.writeText(path);
      notify(label + "のパスをコピーしました。");
    } catch {
      const panel = details.current;
      if (!panel) return;
      panel.open = true;
      const element = panel.querySelectorAll("code")[index];
      const range = document.createRange();
      range.selectNodeContents(element);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      element.scrollIntoView({ block: "nearest" });
      notify(
        "自動コピーできません。詳細欄で選択したパスをコピーしてください。",
      );
    }
  }
  return (
    <section
      aria-label="配置先と実行用フォルダー"
      style={{ overflowWrap: "anywhere", marginBlock: "1rem" }}
    >
      <strong>
        {projectName || shortId(project)} ／ {ctx.lab_id}　
        {ctx.server_id || server}
      </strong>
      <p>
        生成世代 {shortId(ctx.generation_id)}　{ctx.workspace_id} ／{" "}
        {ctx.instance_id}
      </p>
      {placed && (
        <p>
          {run
            ? "実行用コピーの準備が完了しました。"
            : "配布物の保管のみ完了しました。実行用コピーは未作成です。"}
          {run &&
            !limited &&
            !data.kind_review &&
            "台帳公開後、起動前の環境・Image を確認してください。"}
        </p>
      )}
      {placed && <KindReview review={data.kind_review} />}
      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
        {paths.map(([label, path, button], i) => (
          <Button
            key={label}
            variant="secondary"
            onClick={() => copy(label, path, i)}
          >
            {button}
          </Button>
        ))}
      </div>
      <p role="status">{message}</p>
      <details ref={details}>
        <summary>
          フルパス・識別子を表示（転送 ID {shortId(ctx.transfer_id, peers)}）
        </summary>
        <dl>
          {[
            ...paths,
            ["Project ID", ctx.project_id],
            ["Workspace ID", ctx.workspace_id],
            ["Instance ID", ctx.instance_id],
            ["生成世代 ID", ctx.generation_id],
            ["配布アーカイブの SHA-256", ctx.sha256 || ctx.bundle_sha256],
            ["転送 ID", ctx.transfer_id],
          ].map(([label, value]) => (
            <React.Fragment key={label}>
              <dt>{label}</dt>
              <dd style={{ marginInlineStart: 0, marginBottom: "0.5rem" }}>
                <code>{value || "未記録"}</code>
              </dd>
            </React.Fragment>
          ))}
        </dl>
      </details>
    </section>
  );
}

export function PlacementHistory({
  entry,
  revision,
  request,
  project,
  projectName,
  limited,
  peers,
}: {
  entry: {
    id: string;
    server_id: string;
    lab_id: string;
    workspace_id: string;
    instance_id: string;
    generation_id: string;
  };
  revision: number;
  request: (path: string) => Promise<any>;
  project: string;
  projectName: string;
  limited: boolean;
  peers: string[];
}) {
  const [receipt, setReceipt] = useState<any>();
  const [error, fail] = useState("");
  const [loading, load] = useState(false);
  async function read() {
    if (receipt) {
      setReceipt(undefined);
      return;
    }
    load(true);
    fail("");
    try {
      const { data } = await request("jobs/" + entry.id + "/artifacts");
      const r = data?.request;
      if (
        data?.phase !== "COMPLETED" ||
        !data.execution_prepared ||
        r?.transfer_id !== entry.id ||
        r.authorization_project_id !== project ||
        r.server_revision !== revision ||
        r.server_id !== entry.server_id ||
        r.workspace_id !== entry.workspace_id ||
        r.instance_id !== entry.instance_id ||
        r.generation_id !== entry.generation_id ||
        r.lab_id !== entry.lab_id
      ) {
        fail("転送履歴と完了記録が一致しません。実行履歴を確認してください。");
        return;
      }
      setReceipt(data);
    } catch (e: any) {
      fail(e.message);
    } finally {
      load(false);
    }
  }
  return (
    <>
      <Button variant="link" isDisabled={loading} onClick={read}>
        {receipt ? "配置記録を閉じる" : "配置記録を表示"}
      </Button>
      {error && <p role="alert">{error}</p>}
      {receipt && (
        <section aria-label="転送時の記録">
          <p>
            転送完了時の記録です。現在のファイルや稼働状態は再確認していません。
          </p>
          <LabPlacement
            data={receipt}
            project={project}
            projectName={projectName}
            server={entry.server_id}
            limited={limited}
            peers={peers}
          />
        </section>
      )}
    </>
  );
}
