import React from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { LabNavigation } from "./LabNavigation";
import { CliCode } from "./OfflineAnalysis";

export const manualGuideSeconds = 24 * 60 * 60;

function timeLeft(seconds: number) {
  if (seconds < 60) return seconds + " 秒";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " 分";
  return Math.floor(minutes / 60) + " 時間 " + minutes % 60 + " 分";
}

type Guide = {
  cli: string;
  login: "local" | "ssh" | "web" | "jump";
  login_cli?: string;
  valid_seconds: number;
};

type Props = {
  onMethod?: (manual: boolean) => void;
  reportManual?: () => void;
  guideDeadline?: number;
  recheck: () => void;
  preferManual?: boolean;
  data: any;
  jobId: string;
  kind: boolean;
  request: (path: string, body?: object) => Promise<any>;
  confirmStart?: () => void;
};

export function LabLaunchChoice({
  onMethod,
  reportManual,
  guideDeadline,
  recheck,
  data,
  preferManual,
  jobId,
  kind,
  request,
  confirmStart,
}: Props) {
  const group = React.useId();
  const [manual, chooseManual] = React.useState(
    !confirmStart ||
      (!!preferManual && (!kind || data.kind_access?.mode === "direct")),
  );
  const available =
    !kind || (!!confirmStart && data.kind_access?.mode === "direct");
  return (
    <fieldset className="lab-launch-choice">
      <legend>起動方法</legend>
      <p>
        実行先　{data.context.server_id} ／ {data.context.lab_id} ／ 生成世代{" "}
        {data.context.generation_id.slice(0, 8)}… ／ Instance{" "}
        {data.context.instance_id}
      </p>
      <div className="clab-status-actions">
        <label>
          <input
            type="radio"
            name={group}
            checked={!manual && !!confirmStart}
            disabled={!confirmStart}
            onChange={() => { chooseManual(false); onMethod?.(false); }}
          />{" "}
          Alred で起動
        </label>
        <label>
          <input
            type="radio"
            name={group}
            checked={manual && available}
            disabled={!available}
            onChange={() => { chooseManual(true); onMethod?.(true); }}
          />{" "}
          手動で起動
        </label>
      </div>
      {!available && (
        <p>
          kind
          の手動起動には管理者権限、専用サーバーの直接取得設定と起動条件の確認が必要です。Proxy
          は Alred での起動時に設定します。
        </p>
      )}
      {!confirmStart && (
        <p>
          Alred
          での起動にはシステム管理者権限と管理起動の条件を満たす必要があります。
        </p>
      )}
      {!manual && confirmStart && (
        <>
          <p>
            「起動内容を確認」で対象を確認し、本人確認と承認を済ませてから起動します。Alred
            が起動したラボは Alred で停止・撤去できます。
          </p>
          <Button onClick={confirmStart}>起動内容を確認</Button>
        </>
      )}
      {manual && available && (
        <ManualSteps reportManual={reportManual} data={data} jobId={jobId} kind={kind} request={request} guideDeadline={guideDeadline} recheck={recheck} />
      )}
    </fieldset>
  );
}

function ManualSteps({
  reportManual,
  data,
  jobId,
  kind,
  request,
  guideDeadline,
  recheck,
}: Pick<Props, "data" | "jobId" | "kind" | "request" | "guideDeadline" | "recheck" | "reportManual">) {
  const completed = Date.parse(data.observed_at);
  const expires = completed + manualGuideSeconds * 1000;
  const [remaining, setRemaining] = React.useState(() =>
    guideDeadline == null ? undefined : Math.max(0, Math.ceil((guideDeadline - performance.now()) / 1000)),
  );
  const expired = remaining === 0;
  const [accepted, accept] = React.useState(false);
  const [guide, setGuide] = React.useState<Guide>();
  const [issued, setIssued] = React.useState(false);
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const recommendRecheck = remaining != null && remaining <= manualGuideSeconds - 3600 && !expired;
  const ticket = React.useRef(0);
  const deadline = React.useRef(0);
  React.useEffect(() => {
    function clear() {
      ++ticket.current;
      deadline.current = 0;
      setGuide(undefined);
      setBusy(false);
      accept(false);
    }
    function hide() {
      if (document.hidden) clear();
    }
    function update() {
      const end = deadline.current || guideDeadline;
      if (end == null) return;
      const left = Math.max(0, Math.ceil((end - performance.now()) / 1000));
      setRemaining(left);
      if (left === 0 && deadline.current) {
        clear();
        setError("手順の表示を終了しました。起動前確認を再実施してください。");
      }
    }
    const timer = window.setInterval(update, 1000);
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", clear);
    return () => {
      ++ticket.current;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", clear);
    };
  }, [guideDeadline]);
  async function show() {
    const id = ++ticket.current;
    const start = performance.now();
    setBusy(true);
    setError("");
    try {
      const result: Guide = await request(
        "jobs/" + jobId + "/lab-start-guidance",
        kind ? { confirm_manual_kind: accepted } : {},
      );
      if (ticket.current !== id || document.hidden) return;
      const end = Math.min(guideDeadline ?? Infinity, start + result.valid_seconds * 1000);
      const left = Math.ceil((end - performance.now()) / 1000);
      if (
        !Number.isInteger(result.valid_seconds) ||
        result.valid_seconds > manualGuideSeconds ||
        left <= 0 ||
        !result.cli ||
        !["local", "ssh", "web", "jump"].includes(result.login) ||
        (result.login === "ssh" && !result.login_cli)
      )
        throw Error(
          "手順の有効性を確認できません。画面を更新して起動前確認を再実施してください。",
        );
      deadline.current = end;
      setRemaining(left);
      setGuide(result);
      setIssued(true);
    } catch (e) {
      if (ticket.current === id) setError((e as Error).message);
    } finally {
      if (ticket.current === id) setBusy(false);
    }
  }
  return (
    <>
      {Number.isFinite(completed) && (
        <p>
          確認完了　{new Date(completed).toLocaleString("ja-JP")} ／ 表示期限　{new Date(expires).toLocaleString("ja-JP")}（完了から 24 時間）
        </p>
      )}
      {recommendRecheck && !error && (
        <Alert isInline variant="warning" title="起動前確認から 1 時間以上経過しました。">
          実行先の状態が変わっている可能性があります。起動前確認の再実施をお勧めします。
          <Button variant="link" isDisabled={busy} onClick={recheck}>同じ転送記録で起動前確認に戻る</Button>
        </Alert>
      )}
      {!guide && !expired && !error && (
        <p>
          {remaining != null && <strong>手順の表示期限まで約 {timeLeft(remaining)}。 </strong>}
          {kind && !accepted && "実行先での撤去に関する確認欄にチェックを入れてください。"}
          「最新の台帳と期限を確認して手動起動手順を表示」を押してください。
        </p>
      )}
      <p>
        手順を表示しても起動しません。起動と撤去は実行サーバーの端末で行います。
        共有管理網を使う場合は、撤去時に <code>--keep-mgmt-net</code>{" "}
        を付けてください。
      </p>
      <p>
        手動起動前に空き資源、管理 IP、ほかのラボとの競合を実行先で確認してください。
        期限が過ぎたらコピー済みのコマンドも使わず、稼働状態を照会してから再確認してください。
      </p>
      {kind && (
        <Alert
          isInline
          variant="info"
          title="ラボの撤去と同時に kind クラスタも削除されます"
        >
          <p>
            手動起動では Alred に起動記録が残りません。実行先で対象を確認し、
            <code>containerlab destroy</code> でラボ全体を撤去します。
          </p>
          <p>
            起動前に専用環境でほかの操作を止め、管理
            IP、Image、接続元の制限を確認してください。
          </p>
          {!guide && !expired && !error && (
            <label>
              <input
                type="checkbox"
                disabled={busy}
                checked={accepted}
                onChange={(e) => accept(e.target.checked)}
              />{" "}
              稼働確認とラボの撤去は実行サーバーで行います
            </label>
          )}
        </Alert>
      )}
      {error && <Alert isInline variant="warning" title={error} />}
      {!guide && (expired || error) ? (
        <>
          {expired && !error && (
            <Alert isInline variant="warning" title="手動起動手順の表示期限が切れました。">
              同じ転送記録から再確認できます。再転送は不要です。
            </Alert>
          )}
          <Button variant="secondary" isDisabled={busy} onClick={recheck}>
            同じ転送記録で起動前確認に戻る
          </Button>
        </>
      ) : !guide ? (
        <Button
          variant="secondary"
          isDisabled={busy || (kind && !accepted)}
          onClick={show}
        >
          最新の台帳と期限を確認して手動起動手順を表示
        </Button>
      ) : (
        <>
          <strong>手動起動の手順（残り約 {timeLeft(remaining ?? 0)}）</strong>
          <h4>1. 実行サーバーにログイン</h4>
          {guide.login === "local" ? (
            <p>
              Alred の実行ホストで、起動前確認と同じ権限の端末を開きます。SSH
              接続は不要です。
            </p>
          ) : guide.login === "ssh" ? (
            <>
              <p>
                手元の端末で実行します。照合済みのホスト鍵と、ご自身の SSH
                認証情報を使用してください。
              </p>
              <CliCode
                label="実行サーバーへの SSH ログイン"
                code={guide.login_cli!}
                copyLabel="ログインコマンドをコピー"
                rows={2}
              />
            </>
          ) : (
            <p>
              {guide.login === "web"
                ? "この SSH 経路は Web 専用です。"
                : "踏み台経由の接続です。"}
              管理者が別途許可した同じ実行先・ユーザーの SSH
              設定がある場合だけ、手元の端末で次の別名を置き換えてください。別名がない場合はここで止め、管理者に確認してください。
              <br />
              <code>ssh -o StrictHostKeyChecking=yes -- 許可済みのSSH別名</code>
            </p>
          )}
          <h4>2. 実行用フォルダーへ移動して起動</h4>
          {kind && (
            <p>
              専用網、クラスタ、Docker、YAML、Image
              の確認を含みます。確認に失敗した場合は起動行だけを実行せず、状態を再確認してください。
            </p>
          )}
          <p>
            ログイン先とユーザーを確認し、以下をまとめて実行します。移動に失敗すると起動しません。起動済みの場合や結果が不明な場合は再実行しないでください。
          </p>
          <CliCode
            label="実行サーバー上で使用する外部 CLI（未実行）"
            code={guide.cli}
            copyLabel="移動と起動のコマンドをコピー"
            rows={kind ? 12 : 4}
          />
        </>
      )}
      {issued && reportManual && (
        <>
          <p>端末で実行したら稼働確認へ進みます。このボタンで起動や成功判定は行いません。</p>
          <Button isDisabled={busy} onClick={reportManual}>手動起動を実施しました。稼働確認へ進む</Button>
        </>
      )}
    </>
  );
}

export function RuntimeInstructions({ reported }: { reported: boolean }) {
  return (
    <section aria-label="稼働確認の手順" className="lab-launch-choice">
      <Title headingLevel="h3">⑥ 稼働確認</Title>
      {reported && <p>手動起動の申告を受け付けました。稼働は未確認です。起動コマンドを再実行しないでください。</p>}
      <p>端末で確認する場合は、起動した実行サーバーの同じ実行用フォルダーで次を実行します。kind の Node と Pod は対象クラスタの kubeconfig で別途確認してください。</p>
      <CliCode
        label="実行サーバーでの稼働確認"
        copyLabel="確認コマンドをコピー"
        rows={3}
        code="env -u DOCKER_CONTEXT DOCKER_HOST=unix:///var/run/docker.sock containerlab inspect -t topology.clab.yaml"
      />
      <p>Alred で確認する場合は、下の実行先と実行コピーを確認し、「稼働状態の照会を実行」を押してください。</p>
    </section>
  );
}

export function placementLimit(plan: any) {
  if (plan?.build?.kind_review?.managed_candidate) return "";
  if (plan?.build?.restricted || plan?.runtime_binding_required)
    return "kind の起動に必要な Image をすべて固定できないため、起動前確認と自動起動は利用できません。";
  if (
    plan?.management_policy &&
    Object.values<any>(plan.build?.nodes ?? {}).some(
      (node) => node.kind === "linux" && !node.management,
    )
  )
    return "外部管理網で固定管理 IP のない Linux を含むため、起動前確認と自動起動は利用できません。";
  return "";
}

export function launchRequirement(
  base: string | undefined,
  review: any,
  server: any,
) {
  if (base !== "" || !review?.managed_candidate) return { reason: base };
  if (!server)
    return {
      reason:
        "実行サーバーを選択し、kind の Node Image の承認状況を確認してください。",
    };
  const inherit = review.access === "inherit";
  const profile = server.kind_profiles?.find((p: any) =>
    inherit ? p.default === "yes" : p.id === review.access,
  );
  const image: string =
    Object.values<any>(review.clusters ?? {})[0]?.image || "";
  const name = inherit ? "既定の取得設定" : "取得設定「" + review.access + "」";
  const pin = profile?.approved_image;
  if (
    !pin ||
    (image &&
      (image.includes("@")
        ? image !== pin
        : image.replace(/:[^/:]+$/, "") !== pin.split("@")[0]))
  ) {
    const issue = !profile
      ? name +
        "をこの Project で利用できません。設定の登録と Project の許可を確認してください。"
      : !pin
        ? name +
          "で Node Image が未承認です。診断済みの候補から選び、digest を確認して保存してください。"
        : name +
          "の承認内容が異なります。対象の Image と digest を確認してください。";
    return {
      settings: true,
      image,
      reason: (image || "kind") + " ／ " + issue,
    };
  }
  return { reason: "", mode: profile.mode };
}

export function LaunchPreview({
  requirement,
  server,
  check,
  label = "起動前確認へ",
  busy,
}: {
  requirement: ReturnType<typeof launchRequirement>;
  server: string;
  check?: (manual: boolean) => void;
  label?: string;
  busy?: boolean;
}) {
  const nav = React.useContext(LabNavigation);
  const [manual, select] = React.useState(false);
  const group = React.useId();
  const directOnly = requirement.mode && requirement.mode !== "direct";
  const restricted = requirement.settings || requirement.mode;
  const adminRequired = restricted && !nav?.admin;
  const blocked =
    requirement.reason !== "" || (manual && (adminRequired || directOnly));
  return (
    <fieldset className="lab-launch-choice">
      <legend>起動方法</legend>
      <div className="clab-status-actions">
        <label>
          <input
            type="radio"
            name={group}
            checked={!manual}
            onChange={() => select(false)}
          />{" "}
          Alred で起動
        </label>
        <label>
          <input
            type="radio"
            name={group}
            checked={manual}
            onChange={() => select(true)}
          />{" "}
          手動で起動
        </label>
      </div>
      {manual ? (
        <>
          <ol className="lab-launch-steps">
            <li>実行サーバーにログイン</li>
            <li>実行用フォルダーに移動</li>
            <li>Containerlab で起動</li>
            <li>稼働状態を確認</li>
            <li>試験後にラボを撤去</li>
          </ol>
          <p>
            起動前確認に合格すると、ログイン方法と移動・起動・稼働確認のコマンドを表示できます。撤去は対象を確認して実行先で行います。
          </p>
        </>
      ) : (
        <p>
          起動前確認では起動しません。結果を確認し、本人確認と承認を済ませてから起動します。
        </p>
      )}
      {requirement.reason && (
        <p>
          <strong>起動前確認を保留中</strong>　{requirement.reason}
        </p>
      )}
      {adminRequired ? (
        <p>
          kind の起動にはシステム管理者の操作が必要です。{server}{" "}
          の管理者に依頼してください。
        </p>
      ) : (
        requirement.settings &&
        nav?.openServerSetting && (
          <Button
            variant="secondary"
            isDisabled={busy}
            onClick={() =>
              nav.openServerSetting?.(server, "kind", requirement.image)
            }
          >
            Image 取得環境を設定
          </Button>
        )
      )}
      {manual && directOnly && (
        <p>
          この取得経路では「Alred で起動」を選んでください。kind
          の手動手順は直接接続に限ります。
        </p>
      )}
      {!blocked && check && (
        <Button
          variant="secondary"
          isDisabled={busy}
          onClick={() => check(manual)}
        >
          {label}
        </Button>
      )}
    </fieldset>
  );
}
