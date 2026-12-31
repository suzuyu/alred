import React, { useState } from "react";
import { Alert, Button } from "@patternfly/react-core";
import { ClabRefresh } from "./ClabRefresh";
import type { Server } from "./ClabServers";
import { useLabNavigation } from "./LabNavigation";

const actions = {
  delete: "ラボを削除",
  reset: "Project を初期状態に戻す",
  restore: "直前の退避を復元",
};
type Action = keyof typeof actions;
type Preview = {
  name: string;
  project: string;
  action: Action;
  lab: string;
  labs: string[];
  count: number;
  published: boolean;
  drafts: number;
  reservations: {
    lab: string;
    server: string;
    hostname: string;
    ip: string;
    domain: string;
    observed: "used" | "unknown" | "absent";
  }[];
  checks: {
    server: string;
    network: string;
    at?: string;
    reason?: string;
    refresh: boolean;
  }[];
  can_release: boolean;
  revision: number;
  confirmation: string;
};

const statusLabels = {
  used: "使用中",
  unknown: "未確認",
  absent: "使用未検出",
};
function Reservations({
  view,
  busy,
  refresh,
  reload,
}: {
  view: Preview;
  busy: boolean;
  refresh: (server: string) => void;
  reload: () => void;
}) {
  const { openServerSetting } = useLabNavigation();
  const used = view.reservations.some((r) => r.observed === "used");
  const blocked =
    view.action === "restore"
      ? "復元時は予約を解放できません。管理ネットワークで予約を確認してください。"
      : used
        ? "使用中の IP があります。ラボを撤去してから状態を再取得してください。"
        : "未確認の IP があります。下の診断結果を確認してください。";
  const servers = [
    ...new Set([...view.reservations, ...view.checks].map((v) => v.server)),
  ];
  return (
    <Alert
      isInline
      variant={view.can_release ? "info" : "warning"}
      title={
        "管理 IP の予約 " +
        view.reservations.length +
        " 件 ／ " +
        (view.can_release ? "全件を解放できます" : "操作を保留しています")
      }
    >
      <p>
        {view.can_release
          ? "診断時点で、対象の IP はサーバーと Docker で使用されていませんでした。手動起動や他の機器での使用も確認してください。解放した予約は復元できません。"
          : blocked}
      </p>
      {servers.map((server) => {
        const checks = view.checks.filter((v) => v.server === server);
        const rows = view.reservations.filter((v) => v.server === server);
        return (
          <section key={server} style={{ marginBlock: "0.75rem" }}>
            <strong>実行サーバー　{server}</strong>
            {checks.map((v) => (
              <p key={v.network}>
                {v.network} ／{" "}
                {v.at
                  ? "診断 " + new Date(v.at).toLocaleString("ja-JP")
                  : "診断未確認"}
                {v.reason && (
                  <strong style={{ display: "block" }}>{v.reason}</strong>
                )}
              </p>
            ))}
            {rows.length > 0 && (
              <div className="lab-reset-ips">
                <table aria-label={server + " の管理 IP 予約"}>
                  <thead>
                    <tr>
                      <th>Lab ID</th>
                      <th>機器名</th>
                      <th>管理 IP</th>
                      <th>診断結果</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((v) => (
                      <tr key={v.domain + ":" + v.ip}>
                        <td>{v.lab}</td>
                        <td>{v.hostname}</td>
                        <td>{v.ip}</td>
                        <td data-status={v.observed}>
                          {statusLabels[v.observed]}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {checks.some((v) => v.refresh) && (
              <Button
                variant="secondary"
                isDisabled={busy}
                onClick={() => refresh(server)}
              >
                状態を再取得
              </Button>
            )}
            {!view.can_release && openServerSetting && (
              <Button
                variant="link"
                isDisabled={busy}
                onClick={() => openServerSetting(server, "network")}
              >
                管理ネットワークを開く
              </Button>
            )}
          </section>
        );
      })}
      <p>
        10 分以内の診断が必要です。「状態を再取得」には別途本人確認が必要です。
      </p>
      <Button variant="link" onClick={reload} isDisabled={busy}>
        保存済みの診断と再照合
      </Button>
    </Alert>
  );
}

export function LabReset({
  project,
  labs,
  done,
}: {
  project: string;
  labs: string[];
  done: (message: string) => void;
}) {
  const { request, change } = useLabNavigation();
  const [refresh, setRefresh] = useState<Server>();
  async function refreshServer(id: string) {
    setBusy(true);
    setError("");
    try {
      const data = await request("admin/clab-servers");
      const server = data.items.find(
        (item: { server: Server }) => item.server.id === id,
      )?.server;
      if (
        !server ||
        !data.projects.some((p: { id: string }) => p.id === project)
      )
        throw new Error(
          "実行サーバーと Project の利用許可を確認してください。",
        );
      setRefresh(server);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const [busy, setBusy] = useState(false);
  const [target, setTarget] = useState(labs[0] || "");
  const [view, setView] = useState<Preview>();
  const [error, setError] = useState("");
  const base = "projects/" + project + "/lab-reset";
  async function preview(action: Action) {
    setBusy(true);
    setView(undefined);
    setError("");
    try {
      setView(
        await request(
          base +
            "?" +
            new URLSearchParams({
              action,
              lab: action === "delete" ? target : "",
            }),
        ),
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function apply(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (
      !view ||
      busy ||
      refresh ||
      (view.reservations.length && !view.can_release)
    )
      return;
    const form = e.currentTarget;
    const data = new FormData(form);
    const { action, lab, revision, confirmation } = view;
    const payload = {
      action,
      lab,
      revision,
      confirmation,
      reason: data.get("reason"),
      current_password: data.get("password"),
      confirmed: data.has("confirmed"),
      release_confirmed: view.can_release && data.has("confirmed"),
    };
    form.reset();
    setBusy(true);
    setError("");
    try {
      const result = await change(base, payload, revision);
      if (result.pending) {
        done("");
        return;
      }
      done(
        action === "restore"
          ? "退避した計画と台帳の状態を復元しました。"
          : (result.released
              ? "管理 IP の予約を " + result.released + " 件解放しました。"
              : "") +
              "退避が完了しました。同じ Project で新しいラボを作成できます。",
      );
    } catch (e: any) {
      setError(e.message + " 一覧を更新して状態を確認してください。");
    } finally {
      setBusy(false);
      setView(undefined);
    }
  }
  return (
    <details
      className="usage-panel"
      onToggle={(e) => {
        if (!e.currentTarget.open) {
          setView(undefined);
          setError("");
        }
      }}
    >
      <summary>その他（削除・初期化・復元）</summary>
      <p>
        稼働中のラボは先に撤去してください。削除・初期化で実行サーバーの設定は変更しません。Project
        名・権限・元資料・生成ファイルと監査記録は保持します。
      </p>
      <p>
        変換だけをやり直す場合は、下の世代から「生成条件を初期化」を選びます。
      </p>
      <div
        style={{
          display: "flex",
          gap: "0.75rem",
          flexWrap: "wrap",
          alignItems: "center",
        }}
      >
        {labs.length > 1 && (
          <label>
            対象の Lab ID{" "}
            <select
              value={target}
              disabled={busy}
              onChange={(e) => {
                setView(undefined);
                setTarget(e.target.value);
              }}
            >
              {labs.map((id) => (
                <option key={id}>{id}</option>
              ))}
            </select>
          </label>
        )}
        {labs.length > 0 && (
          <Button
            variant="secondary"
            isDanger
            isDisabled={busy}
            onClick={() => preview("delete")}
          >
            ラボを削除（{target}）
          </Button>
        )}
        <Button
          variant="secondary"
          isDanger
          isDisabled={busy}
          onClick={() => preview("reset")}
        >
          {actions.reset}
        </Button>
        <Button
          variant="link"
          isDisabled={busy}
          onClick={() => preview("restore")}
        >
          {actions.restore}
        </Button>
      </div>
      {busy && <p role="status">処理中です。画面を閉じずにお待ちください。</p>}
      {error && <Alert variant="danger" isInline title={error} />}
      {view && (
        <section className="lab-reset-review" aria-label="対象と影響の確認">
          <h3>
            {view.name} ／ {actions[view.action]}
          </h3>
          <p>
            対象の Lab ID　{view.labs.join("、") || "なし"} ／ 計画 {view.count}{" "}
            件 ／ 公開台帳 {view.published ? "あり" : "なし"} ／ 構成下書き{" "}
            {view.drafts} 件
          </p>
          <p>
            {view.action === "restore"
              ? "実行先の状態・管理 IP は復元しません。再利用前に管理網と割り当てを確認してください。"
              : (view.action === "delete"
                  ? "この Lab ID の公開台帳と未公開を含む全計画を一覧から外します。"
                  : "この Project の全ラボの台帳・計画と構成下書きを初期化します。") +
                " 保存済みの生成条件は無効になります。次の計画作成や初期化まで、直前の退避を復元できます。"}
          </p>
          {view.reservations.length ? (
            <Reservations
              view={view}
              busy={busy}
              refresh={refreshServer}
              reload={() => preview(view.action)}
            />
          ) : (
            <p>管理 IP の予約はありません。</p>
          )}
          {refresh && (
            <ClabRefresh
              server={refresh}
              projects={[{ id: project, name: view.name }]}
              activeProject={project}
              get={request}
              change={change}
              networkOpen={false}
              close={() => {
                setRefresh(undefined);
                void preview(view.action);
              }}
              completed={async (state, message) => {
                setRefresh(undefined);
                await preview(view.action);
                if (state !== "succeeded")
                  setError(
                    "状態を再取得できませんでした。実行履歴を確認してください。" +
                      message,
                  );
              }}
            />
          )}
          {!refresh && (!view.reservations.length || view.can_release) && (
            <form
              onSubmit={apply}
              style={{ display: "grid", gap: 12, maxWidth: "46rem" }}
            >
              <label>
                <input type="checkbox" name="confirmed" required />{" "}
                対象と影響を確認しました。対象のラボは稼働していません。
                {view.can_release &&
                  "表示された管理 IP はすべて未使用です。予約の解放を承認します。"}
              </label>
              <label>
                変更理由
                <input
                  style={{ width: "100%" }}
                  name="reason"
                  required
                  maxLength={500}
                  pattern=".*\S.*"
                />
              </label>
              <label>
                ログイン中の Alred 管理者のパスワード
                <input
                  style={{ width: "100%" }}
                  name="password"
                  required
                  type="password"
                  autoComplete="current-password"
                />
              </label>
              <div>
                <Button
                  type="submit"
                  variant={view.action === "restore" ? "primary" : "danger"}
                  isDisabled={busy}
                >
                  {view.can_release
                    ? view.action === "reset"
                      ? "管理 IP を解放して Project を初期化"
                      : "管理 IP を解放してラボを削除"
                    : "確認して" + actions[view.action]}
                </Button>
                <Button
                  variant="link"
                  onClick={() => setView(undefined)}
                  isDisabled={busy}
                >
                  キャンセル
                </Button>
              </div>
            </form>
          )}
        </section>
      )}
    </details>
  );
}

export function ResumeLabReset({
  project,
  reload,
}: {
  project: string;
  reload: () => void;
}) {
  const { projects, change } = useLabNavigation();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const scope = projects.find((v) => v.id === project);
  if (!scope) return null;
  return (
    <details className="usage-panel">
      <summary>中断した台帳整理を再開（{scope.name}）</summary>
      <p>
        削除・初期化・復元の確定後、公開ファイルの整理が中断した場合だけ使用します。新しい削除は行いません。
      </p>
      <form
        style={{ display: "grid", gap: 12, maxWidth: "46rem" }}
        onSubmit={async (e) => {
          e.preventDefault();
          if (busy) return;
          const data = new FormData(e.currentTarget);
          e.currentTarget.reset();
          setBusy(true);
          setError("");
          try {
            const result = await change(
              "projects/" + project + "/lab-reset-resume",
              {
                current_password: data.get("password"),
                reason: data.get("reason"),
              },
            );
            if (result.pending)
              setError(
                "処理を完了できません。管理者がファイルの差異・空き容量・権限を確認してください。",
              );
            else reload();
          } catch (e: any) {
            setError(e.message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          再開理由 <input name="reason" required maxLength={500} />
        </label>
        <label>
          ログイン中の Alred 管理者のパスワード{" "}
          <input
            name="password"
            type="password"
            required
            autoComplete="current-password"
          />
        </label>
        <Button type="submit" isDisabled={busy}>
          確定済みの整理を再開
        </Button>
        {error && <Alert isInline variant="warning" title={error} />}
      </form>
    </details>
  );
}
