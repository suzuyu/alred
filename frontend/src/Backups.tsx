import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Spinner,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";
type Request = (path: string, body?: object) => Promise<any>;
const phases: Record<string, string> = {
  snapshot: "整合 snapshot を取得中（通常の更新を一時停止）",
  compress: "圧縮中",
  encrypt: "暗号化中",
  verify: "復号・整合性を検証中",
  finished: "処理を終了",
};
const states: Record<string, string> = {
  queued: "開始待ち",
  running: "実行中",
  cancel_requested: "中断待ち",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "中断済み",
  unknown: "結果不明",
};
const size = (n: number) =>
  `${(n / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 1 })} MiB`;
export function Backups({
  request,
  manage,
}: {
  request: Request;
  manage: Request;
}) {
  const api = useRef(request);
  api.current = request;
  const [data, setData] = useState<any>(null),
    [plan, setPlan] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [profile, setProfile] = useState("management-config"),
    [history, setHistory] = useState("latest");
  const [git, setGit] = useState(false),
    [operations, setOperations] = useState(false),
    [images, setImages] = useState(false);
  const [directory, setDirectory] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [secret, setSecret] = useState(""),
    [repeat, setRepeat] = useState("");
  const [confirmed, setConfirmed] = useState(false),
    [busy, setBusy] = useState(false),
    [cancelled, setCancelled] = useState(false),
    [error, setError] = useState("");
  const [pauseConfirmed, setPauseConfirmed] = useState(false);
  const [limitsConfirmed, setLimitsConfirmed] = useState(false);
  const active =
    job && ["queued", "running", "cancel_requested"].includes(job.state);
  async function reload() {
    const v = await api.current("admin/backups");
    setData(v);
    setDirectory(v.policy.directory);
  }
  useEffect(() => {
    let live = true;
    api
      .current("admin/backups")
      .then((v) => {
        if (live) {
          setData(v);
          setDirectory(v.policy.directory);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, []);
  useEffect(() => {
    if (!job?.id || !active) return;
    let live = true,
      timer: number;
    async function poll() {
      try {
        const v = await api.current(`admin/backups/jobs/${job.id}`);
        if (!live) return;
        setJob(v);
        if (!["queued", "running", "cancel_requested"].includes(v.state)) {
          await reload();
          return;
        }
      } catch (e: any) {
        if (live) setError(e.message);
      }
      if (live) timer = window.setTimeout(poll, 1000);
    }
    poll();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [job?.id, !!active]);
  function changed(action: () => void) {
    action();
    setPlan(null);
    setConfirmed(false);
    setPauseConfirmed(false);
    setLimitsConfirmed(false);
  }
  async function estimate() {
    setBusy(true);
    setError("");
    setConfirmed(false);
    setPauseConfirmed(false);
    setLimitsConfirmed(false);
    setPlan(null);
    try {
      setPlan(
        await api.current("admin/backups/plan", {
          revision: data.policy.revision,
          profile,
          config_history: profile === "full" ? "all" : history,
          include_config_git: git,
          include_operations: operations,
          include_images: images,
        }),
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function create() {
    setBusy(true);
    setError("");
    try {
      const v = await manage("admin/backups/create", {
        revision: plan.destination_revision,
        plan_id: plan.id,
        passphrase: secret,
        confirmed: confirmed && pauseConfirmed && limitsConfirmed,
        current_password: password,
        reason,
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      setJob(v);
      setCancelled(false);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
      setSecret("");
      setRepeat("");
      setPassword("");
      setConfirmed(false);
    }
  }
  async function save() {
    setBusy(true);
    setError("");
    try {
      await manage("admin/backups/policy", {
        revision: data.policy.revision,
        directory,
        current_password: password,
        reason,
      });
      setPlan(null);
      await reload();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  if (!data)
    return error ? (
      <Alert isInline variant="danger" title={error} />
    ) : (
      <Spinner aria-label="バックアップ設定を読込中" />
    );
  const disabled = busy || !!active;
  return (
    <section aria-label="バックアップ管理">
      <Title headingLevel="h1">バックアップ</Title>
      <p>
        全 Project と Web 管理データが対象です。ヘッダーの
        Project・機器範囲では限定しません。稼働中の機器・kind
        内部データは含みません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <details>
        <summary>保存先の設定</summary>
        <p>初期は自動削除しません。保存先は対象 root の外に置きます。</p>
        <FormGroup label="バックアップ保存先" fieldId="backup-directory">
          <TextInput
            id="backup-directory"
            value={directory}
            isDisabled={disabled}
            onChange={(_, v) => setDirectory(v)}
          />
        </FormGroup>
        <Button
          isDisabled={disabled || !password || !reason || !directory}
          onClick={save}
        >
          保存先を更新
        </Button>
        <p>更新には下の本人確認用パスワード・操作理由を使用します。</p>
      </details>
      <Title headingLevel="h2">1. 対象と容量を確認</Title>
      <Form>
        <FormGroup label="バックアップ対象" fieldId="backup-profile">
          <FormSelect
            id="backup-profile"
            value={profile}
            isDisabled={disabled}
            onChange={(_, v) =>
              changed(() => {
                setProfile(v);
                if (v === "management") setHistory("latest");
              })
            }
          >
            <FormSelectOption value="management" label="管理データのみ" />
            <FormSelectOption
              value="management-config"
              label="管理データ＋最新 Config（推奨）"
            />
            <FormSelectOption
              value="management-latest"
              label="管理データ＋機器別の最新 Config・ログ"
            />
            <FormSelectOption
              value="full"
              label="保存データ全体（全保持世代・operations を含む）"
            />
          </FormSelect>
        </FormGroup>
        <FormGroup label="Config 世代" fieldId="backup-history">
          <FormSelect
            id="backup-history"
            value={profile === "full" ? "all" : history}
            isDisabled={
              disabled || profile === "management" || profile === "full"
            }
            onChange={(_, v) => changed(() => setHistory(v))}
          >
            <FormSelectOption value="latest" label="最新成功のみ" />
            <FormSelectOption value="all" label="全保持世代" />
          </FormSelect>
        </FormGroup>
        <Checkbox
          id="backup-git"
          label="Config Git の全履歴も含む"
          isChecked={profile === "full" || git}
          isDisabled={disabled || profile === "full"}
          onChange={(_, v) => changed(() => setGit(v))}
        />
        <Checkbox
          id="backup-operations"
          label="operations の全保持分も含む"
          isChecked={profile === "full" || operations}
          isDisabled={disabled || profile === "full"}
          onChange={(_, v) => changed(() => setOperations(v))}
        />
        <Checkbox
          id="backup-images"
          label="保管済み Image archive も含む"
          isChecked={images}
          isDisabled={disabled}
          onChange={(_, v) => changed(() => setImages(v))}
        />
        <Button isDisabled={disabled} onClick={estimate}>
          対象・容量を見積もる
        </Button>
      </Form>
      {plan && (
        <>
          <p>
            Project: {plan.project_count} ／ 対象 file: {plan.estimate.files} ／
            選択容量: {size(plan.estimate.logical_bytes)} ／
            作業用の追加容量目安: {size(plan.estimate.peak_additional_bytes)}
          </p>
          <p>
            圧縮率を仮定せず、一時コピー・暗号化・復号検証の空きを確保します。見積り時点ではデータを固定していません。
          </p>
          <div className="account-table-scroll">
            <table className="account-table" aria-label="バックアップ容量内訳">
              <thead>
                <tr>
                  <th>分類</th>
                  <th>ファイル数</th>
                  <th>容量</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(plan.estimate.categories).map(
                  ([name, v]: [string, any]) => (
                    <tr key={name}>
                      <td>{name}</td>
                      <td>{v.files}</td>
                      <td>{size(v.logical_bytes)}</td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
          <Alert
            isInline
            variant={
              ["ok", "warning"].includes(plan.estimate.capacity.status)
                ? "info"
                : "danger"
            }
            title={`容量判定: ${plan.estimate.capacity.status}`}
          />
          <details>
            <summary>収録・除外と外部設定の対応</summary>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {JSON.stringify(plan.metadata, null, 2)}
            </pre>
          </details>
          <CliCode label="見積りの同等 CLI" code={plan.cli_plan} />
          <CliCode label="バックアップ作成の同等 CLI" code={plan.cli_create} />
          <p>
            CLI 作成時は WebUI を停止してから実行します。作成済み plan
            は再実行できません。
          </p>
        </>
      )}
      <Title headingLevel="h2">2. 暗号化して保管</Title>
      <Form>
        <FormGroup
          label="バックアップ専用 passphrase（24〜128 文字）"
          fieldId="backup-passphrase"
        >
          <TextInput
            id="backup-passphrase"
            type="password"
            autoComplete="new-password"
            value={secret}
            isDisabled={disabled}
            onChange={(_, v) => setSecret(v)}
          />
        </FormGroup>
        <FormGroup
          label="バックアップ専用 passphrase（確認）"
          fieldId="backup-passphrase-confirm"
        >
          <TextInput
            id="backup-passphrase-confirm"
            type="password"
            autoComplete="new-password"
            value={repeat}
            isDisabled={disabled}
            onChange={(_, v) => setRepeat(v)}
          />
        </FormGroup>
        <FormGroup label="本人確認用パスワード" fieldId="backup-password">
          <TextInput
            id="backup-password"
            type="password"
            autoComplete="current-password"
            value={password}
            isDisabled={disabled}
            onChange={(_, v) => setPassword(v)}
          />
        </FormGroup>
        <FormGroup label="操作理由" fieldId="backup-reason">
          <TextInput
            id="backup-reason"
            value={reason}
            isDisabled={disabled}
            onChange={(_, v) => setReason(v)}
          />
        </FormGroup>
        <Checkbox
          id="backup-confirm"
          label="passphrase を archive と別に保管します。紛失すると復号できないことを確認しました"
          isChecked={confirmed}
          isDisabled={disabled || !plan}
          onChange={(_, v) => setConfirmed(v)}
        />
        <Checkbox
          id="backup-pause-confirm"
          label="整合 snapshot の間は CLI／Web の更新を保留することを確認しました"
          isChecked={pauseConfirmed}
          isDisabled={disabled || !plan}
          onChange={(_, v) => setPauseConfirmed(v)}
        />
        <Checkbox
          id="backup-limits-confirm"
          label="対象・容量と、収録しない履歴・実行証跡が復元できないことを確認しました"
          isChecked={limitsConfirmed}
          isDisabled={disabled || !plan}
          onChange={(_, v) => setLimitsConfirmed(v)}
        />
        <Button
          isDisabled={
            disabled ||
            !plan ||
            !confirmed ||
            !pauseConfirmed ||
            !limitsConfirmed ||
            secret.length < 24 ||
            secret.length > 128 ||
            secret !== repeat ||
            !password ||
            !reason ||
            !["ok", "warning"].includes(plan?.estimate.capacity.status)
          }
          onClick={create}
        >
          バックアップを作成
        </Button>
      </Form>
      <p>
        passphrase は永続保存しません。紛失すると復号できないため、archive
        と別に保管してください。整合 snapshot の間は通常の更新を一時停止します。
      </p>
      {job && (
        <section aria-label="バックアップの実行状況">
          <Title headingLevel="h2">
            実行状態: {states[job.state] || job.state}
          </Title>
          {active && <Spinner aria-label="バックアップ作成中" />}
          <p role="status">
            {phases[job.backup_progress?.phase] || "受付済み・開始待ち"}
          </p>
          {job.error && <Alert isInline variant="danger" title={job.error} />}
          <p>Job: {job.id}</p>
          {active && (
            <Button
              isDisabled={cancelled}
              onClick={() =>
                api
                  .current(`admin/backups/jobs/${job.id}/cancel`, {})
                  .then(() => setCancelled(true))
                  .catch((e) => setError(e.message))
              }
            >
              {cancelled ? "中断要求を受付けました" : "バックアップを中断"}
            </Button>
          )}
        </section>
      )}
      <Title headingLevel="h2">保管済みバックアップ・試行結果</Title>
      {data.items.length === 0 && <p>保管済みバックアップはありません。</p>}
      <div className="account-table-scroll">
        <table className="account-table" aria-label="バックアップ一覧">
          <thead>
            <tr>
              <th>Plan ID</th>
              <th>状態</th>
              <th>容量</th>
              <th>取得</th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((v: any) => (
              <tr key={v.plan_id}>
                <td>{v.plan_id}</td>
                <td>{v.phase}</td>
                <td>{v.encrypted_bytes ? size(v.encrypted_bytes) : "—"}</td>
                <td>
                  {v.phase === "COMPLETED" ? (
                    <a href={`/api/v1/admin/backups/${v.plan_id}/download`}>
                      暗号化 archive をダウンロード
                    </a>
                  ) : (
                    "出力状態を確認してください"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p>
        復元検証は CLI の backup verify／restore-check
        で隔離先に対して実施できます。稼働環境への最終切替は実装中です。
      </p>
    </section>
  );
}
