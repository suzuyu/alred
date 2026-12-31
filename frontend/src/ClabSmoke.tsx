import { TrialView, titles } from "./ClabTrial";
import React, { useState } from "react";
import { Button, Alert } from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";

export const smokeLabels: Record<string, string> = {
  run: "Containerlab の一括試験",
  prepare: "1/5　構成と起動条件を確認",
  start: "2/5　転送して 2 台を起動",
  ping: "3/5　疎通を確認（3 回）",
  stop: "4/5　2 台を停止",
  destroy: "5/5　試験資源を撤去",
  inspect: "試験の状態を照会",
};
const phases: Record<string, string> = {
  prepared: "起動前の確認",
  running: "稼働中",
  tested: "疎通試験済み",
  partial: "一部起動・停止が必要です",
  stopped: "停止済み",
  removed: "撤去済み",
};
const steps = [
  ["prepare", "構成を確認"],
  ["start", "2 台を起動"],
  ["ping", "ping で疎通確認"],
  ["stop", "2 台を停止"],
  ["destroy", "試験資源を撤去"],
];

export function SmokeSteps({ next }: { next?: string }) {
  return (
    <ol className="clab-smoke-steps" aria-label="動作試験の流れ">
      {steps.map(([action, label], index) => (
        <li key={action} aria-current={action === next ? "step" : undefined}>
          {index + 1}. {label}
        </li>
      ))}
    </ol>
  );
}

export function ClabSmoke({
  server,
  project,
  projectName,
  batchOffered,
  diagnoseLabel,
  blocked,
  ready,
  result,
  trial,
  setTrial,
  submit,
  get,
  auth,
  children,
}: {
  server: any;
  project: string;
  projectName: string;
  batchOffered: boolean;
  diagnoseLabel: string;
  blocked: boolean;
  ready: boolean;
  result: any;
  trial: string;
  setTrial: (id: string) => void;
  submit: (action: string, id?: string, confirmation?: string) => void;
  get: (path: string) => Promise<any>;
  auth?: () => void;
  children: React.ReactNode;
}) {
  const [recent, setRecent] = useState<any[]>([]);
  const [message, setMessage] = useState("");
  const d = result?.data;
  const extended = d?.pattern && d.pattern !== "linux";
  const labels: Record<string, string> = extended
    ? {
        ...smokeLabels,
        start: "試験用の構成を転送して起動",
        stop: "試験用の機器を停止",
        ping:
          d.pattern === "boot"
            ? "起動確認を記録（疎通は対象外）"
            : smokeLabels.ping,
      }
    : smokeLabels;
  async function history() {
    try {
      const entries = new Map<string, any>();
      for (const job of (await get("jobs")).items) {
        const r = job.result;
        if (
          r?.setup_stage === "smoke" &&
          r.server_id === server.id &&
          r.smoke_project === project &&
          !entries.has(r.test_id)
        )
          entries.set(r.test_id, r);
      }
      setRecent([...entries.values()]);
      setMessage(
        entries.size
          ? "最近の試験を選択して照会してください。"
          : "最近の履歴に試験がありません。",
      );
    } catch (e) {
      setMessage((e as Error).message);
    }
  }
  const actions = Object.keys(d?.confirmations || {});
  const pendingTrial = !!trial && trial !== d?.test_id;
  const next = actions.includes("ping") ? "ping" : actions[0];
  const fresh = !pendingTrial && (!d || d.phase === "removed");
  const needsLookup =
    pendingTrial || (!!d && !actions.length && d.phase !== "removed");
  const canPrepare = ready && !!project && fresh && !d?.batch;
  return (
    <details
      className="clab-workspace clab-smoke"
      open={ready || !!d || !!trial}
      style={{ overflowWrap: "anywhere" }}
    >
      <summary>
        {extended
          ? titles[d.pattern] + "の結果"
          : d?.batch
            ? "Linux 2 台の一括試験結果"
            : batchOffered && !ready
              ? "個別操作・過去の試験の照会"
              : "Linux 2 台で動作確認"}
      </summary>
      <section
        id={d ? "clab-report" : "clab-smoke"}
        tabIndex={-1}
        aria-label={extended ? titles[d.pattern] : "Linux 動作確認"}
      >
        <p>
          実行先　<strong>{server.id}</strong>
          {project && (
            <>
              　／　Project　<strong>{projectName}</strong>
            </>
          )}
        </p>
        {!pendingTrial && !extended && !d?.batch && !batchOffered && (
          <>
            {!d && (
              <p>
                Containerlab で Linux コンテナ 2 台を起動し、直結した 2 台の間で
                ping を最大 3 回送ります。通常ラボの作成・転送は不要です。
              </p>
            )}
            <SmokeSteps next={canPrepare ? "prepare" : next} />
          </>
        )}
        {!project && (
          <p>
            「環境確認に利用する Project」で試験用の lab Project
            を選んでください。
          </p>
        )}
        {pendingTrial && (
          <p role="status">
            選択した試験 ID
            で「試験の状態を照会」を押してください。新しい試験を始める場合は ID
            欄を空にします。
          </p>
        )}
        {d && !pendingTrial && (
          <>
            {d.phase === "removed" && (
              <Alert
                isInline
                variant={
                  (d.passed ?? d.ping.status === "合格") ? "success" : "warning"
                }
                title={
                  d.passed
                    ? d.pattern && d.pattern !== "linux"
                      ? "動作試験合格　" +
                        titles[d.pattern] +
                        " と停止・撤去を確認しました。"
                      : "動作試験合格　Linux 2 台の起動・疎通・停止・撤去を確認しました。"
                    : d.passed === false && d.ping.status === "合格"
                      ? "合格条件を満たしていません。試験の記録を確認してください。"
                      : d.ping.status === "合格"
                        ? "疎通に合格し、試験資源を撤去しました。"
                        : d.ping.status === "未送信"
                          ? "疎通を行わずに試験資源を撤去しました。"
                          : "試験資源を撤去しました。疎通の合格は確認できませんでした。"
                }
              />
            )}
            {!d.batch && (
              <h3>{phases[d.phase] || "状態未確定・自動再送しません"}</h3>
            )}
            <p>
              試験 ID　{d.test_id} ／ {d.fixed.login.user} ／ Containerlab{" "}
              {d.fixed.version} ／ 最終更新{" "}
              {new Date(d.updated).toLocaleString("ja-JP")}
            </p>
            {d.external_ping && (
              <p>
                Alred から管理 IP への ping　
                {Object.entries(d.external_ping)
                  .map(
                    ([h, ok]) =>
                      h + " " + (ok ? "合格" : "応答を確認できません"),
                  )
                  .join(" ／ ")}
              </p>
            )}
            <dl className="clab-facts">
              <div>
                <dt>起動</dt>
                <dd>{d.startup}</dd>
              </div>
              <div>
                <dt>疎通</dt>
                <dd>
                  {d.ping.status}{" "}
                  {d.ping.sent != null &&
                    `送信 ${d.ping.sent} ／ 応答 ${d.ping.received} ／ 損失 ${d.ping.lost}`}
                </dd>
              </div>
              <div>
                <dt>停止</dt>
                <dd>{d.stop}</dd>
              </div>
              <div>
                <dt>撤去</dt>
                <dd>{d.cleanup}</dd>
              </div>
            </dl>
            {next && (
              <p>
                <strong>次の操作　{labels[next]}</strong>
                {next === "ping" && "　送信せずに停止することもできます。"}
              </p>
            )}
            {d.phase !== "removed" &&
              d.ping.status !== "合格" &&
              d.pattern !== "boot" &&
              d.ping.status !== "未送信" && (
                <Alert
                  isInline
                  variant="warning"
                  title="疎通の合格を確認できません。再送せず、停止・撤去を確認してください。"
                />
              )}
            {d.preview && (
              <>
                <p>{d.image_status}</p>
                <TrialView view={d.preview} phase={d.phase} guests={d.guests} />
              </>
            )}
            <details>
              <summary>実行先・固定 Image と確認記録</summary>
              <p>
                {d.directory || server.runtime_root + "/smoke-" + d.test_id}
              </p>
              {Object.entries<any>(d.fixed.images.images).map(
                ([ref, image]) => (
                  <p key={ref}>
                    {ref} ／ {image.pinned} ／ {image.id}
                  </p>
                ),
              )}
              <p>
                実行 YAML の SHA256　
                {d.preview?.execution_yaml_sha256 ??
                  d.fixed.images.derived_topology_sha256}
              </p>
            </details>
            {d.interrupted && (
              <p>
                一時中断した工程　{labels[d.interrupted]}
                。同じ操作は再送せず、再照合できた結果を表示しています。
              </p>
            )}
            {!d.preview && d.phase === "prepared" && (
              <p>
                left と right を直結し、外部接続・管理 IP なしで左から右へ最大 3
                回送信します。停止後、この試験のコンテナ・専用ネットワーク・配置だけを撤去し、操作記録を残します。
              </p>
            )}
            {!actions.length && d.phase !== "removed" && (
              <Alert
                isInline
                variant="warning"
                title="結果が未確定です。同じ試験 ID で再照会し、残存物があれば管理者に確認してください。"
              />
            )}
          </>
        )}
        {canPrepare && (
          <p>
            <strong>
              {d
                ? "もう一度試験する場合"
                : "個別に進める場合は 1/5 で構成を確認します。"}
            </strong>{" "}
            実行先の承認済み network-multitool と起動条件を確認し、試験 ID
            を自動発行します。実際の起動は 2/5 です。
          </p>
        )}
        {fresh && !ready && (
          <p>
            個別の試験を開始する場合は運用ユーザーで「{diagnoseLabel}
            」を押し、診断結果の不足項目を解消してください。診断では起動しません。
          </p>
        )}
        {project && auth && (canPrepare || needsLookup || !!next) && (
          <p>
            SSH の接続情報を入力してください。
            <Button variant="link" onClick={auth}>
              SSH 認証欄へ
            </Button>
          </p>
        )}
        {children}
        {!pendingTrial &&
          actions.map((a) => (
            <Button
              key={a}
              variant={a === next ? "primary" : "secondary"}
              isDisabled={blocked || !project || trial !== d.test_id}
              onClick={() => submit(a, d.test_id, d.confirmations[a])}
            >
              {labels[a]}
            </Button>
          ))}
        {canPrepare && (
          <details>
            <summary>Linux 2 台を工程ごとに確認する場合</summary>
            <Button
              variant="secondary"
              isDisabled={blocked || !project}
              onClick={() => submit("prepare")}
            >
              {smokeLabels.prepare}
            </Button>
          </details>
        )}
        <details open={needsLookup} className="clab-advanced">
          <summary>過去の試験を再開・照会</summary>
          <p>
            新規試験では入力不要です。同じ
            Project・実行先・接続経路で履歴から選ぶか、発行済みの試験 ID
            を入力し、認証情報と理由を入力して照会します。
          </p>
          <div className="lab-actions">
            <label>
              試験 ID{" "}
              <input
                style={{ maxWidth: "100%", width: "20rem" }}
                value={trial}
                onChange={(e) => setTrial(e.target.value.trim())}
              />
            </label>
            <Button
              variant="secondary"
              isDisabled={blocked || !project || !/^[0-9a-f]{32}$/.test(trial)}
              onClick={() => submit("inspect", trial)}
            >
              {smokeLabels.inspect}
            </Button>
            <Button variant="link" isDisabled={!project} onClick={history}>
              履歴から再開
            </Button>
          </div>
          <p role="status">{message}</p>
          {recent.map((r) => (
            <Button
              key={r.test_id}
              variant="link"
              onClick={() => setTrial(r.test_id)}
            >
              {titles[r.pattern || "linux"]}　{r.test_id}　
              {phases[r.phase] || "要照会"}
            </Button>
          ))}
        </details>
        {d && !pendingTrial && (
          <details>
            <summary>同等の CLI</summary>
            {result.cli ? (
              <>
                {d.selection ? (
                  <p>
                    下記の preview で構成を確認し、返された plan を --plan
                    に渡して実行してください。
                  </p>
                ) : (
                  d.batch && (
                    <p>
                      以下は CLI
                      での個別確認用です。一括試験を新しく承認して実行する場合は
                      --plan の JSON に{" "}
                      <code>
                        {JSON.stringify({
                          stage: "smoke",
                          action: "run",
                          approve: "start-ping-stop-destroy",
                        })}
                      </code>{" "}
                      を指定します。
                    </p>
                  )
                )}
                <p>
                  CLI では別の試験 ID と確認値を使います。各操作は action と
                  test_id を指定し、直前の confirmations から対応する値を
                  --confirmation に渡します。
                </p>
                <CliCode label="動作確認の開始" code={result.cli} />
              </>
            ) : (
              <p>Web 専用の経路です。</p>
            )}
          </details>
        )}
      </section>
    </details>
  );
}
