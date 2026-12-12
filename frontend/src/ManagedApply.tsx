import React, { useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { CliCode } from "./OfflineAnalysis";

export function ManagedApply({
  ident,
  view,
  request,
  accepted,
  action = "apply",
}: {
  action?: string;
  ident: string;
  view: any;
  request: (path: string, body?: object) => Promise<any>;
  accepted: (id: string) => void;
}) {
  const label = (
    {
      apply: "投入",
      after: "after 正常性確認",
      "verify-rollback": "切り戻し後の正常性確認",
      save: "設定保存",
      rollback: "rollback",
      "save-rollback": "復旧後保存",
    } as Record<string, string>
  )[action];
  const heading =
    action === "apply"
      ? "承認済み Config の投入"
      : `承認済み Operation の${label}`;
  const [bastion, setBastion] = useState<any>(null);
  const [username, setUsername] = useState(""),
    [password, setPassword] = useState("");
  const [port, setPort] = useState(
      String(
        ["after", "verify-rollback"].includes(action)
          ? view.before.ssh_port || 22
          : 22,
      ),
    ),
    [useEnable, setUseEnable] = useState(false),
    [enable, setEnable] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [phrase, setPhrase] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  function reset() {
    setPreview(null);
    setPhrase("");
    setError("");
  }
  const isHealth = ["after", "verify-rollback"].includes(action);
  const targets = isHealth ? view.before.hosts : view.targets;
  const endpoint = isHealth ? "managed-health" : "managed";
  const body = {
    bastion,
    action,
    scope_id: view.scope_id,
    plan_job: ident,
    targets,
    username,
    ssh_port: Number(port),
    use_enable: useEnable,
  };
  const quote = (value: string) =>
    /^[\w@%+=:,./-]+$/.test(value)
      ? value
      : "'" + value.replaceAll("'", "'\"'\"'") + "'";
  const cliBase = view.execution_cli_base;
  const bastionArgs = bastion
    ? [
        "--ssh-bastion-route",
        bastion.route_id,
        "--bastion-auth",
        bastion.method,
        ...(bastion.method === "runtime-password"
          ? ["--bastion-username", bastion.username, "--ask-bastion-pass"]
          : ["--ask-bastion-key-passphrase"]),
      ]
    : [];
  const changeCli =
    cliBase &&
    username.trim() &&
    Number.isInteger(Number(port)) &&
    Number(port) >= 1 &&
    Number(port) <= 65535
      ? `cd ${quote(cliBase.cwd)} &&\nALRED_SSH_PORT=${Number(port)} ` +
        [
          "alred",
          "overlay-change",
          action,
          ...cliBase.arguments,
          ...bastionArgs,
          "--username",
          username,
          "--ask-pass",
          ...(useEnable ? ["--ask-become-pass"] : []),
        ]
          .map(quote)
          .join(" ")
      : "";
  const healthCli =
    cliBase && username.trim()
      ? `cd ${quote(cliBase.cwd)} &&\n` +
        [
          "alred",
          "health-check",
          action === "after" ? "after" : "rollback",
          "--collect",
          ...(action === "after" ? ["--retry"] : []),
          ...cliBase.health_arguments,
          ...bastionArgs,
          "--username",
          username,
          "--ask-pass",
          ...(useEnable ? ["--ask-become-pass"] : []),
        ]
          .map(quote)
          .join(" ")
      : "";
  const cli = view.bastion_route ? "" : isHealth ? healthCli : changeCli;
  async function prepare() {
    setBusy(true);
    setError("");
    try {
      const value = await request(
        `projects/${view.project_id}/${endpoint}-preview`,
        body,
      );
      setPreview({ ...value, request_key: crypto.randomUUID() });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label={`承認済み Overlay の${label}`}>
      <Title headingLevel="h3">{heading}</Title>
      <p>
        {isHealth
          ? "before で固定した全観測対象を、固定した並列数・接続条件で収集します。設定投入・保存は実行しません。機器の読み取りアクセスと変更予約が必要です。"
          : "ヘッダーで対象 Fabric の「変更・保存を許可」を選び、変更予約を取得してください。承認した機器・Config を 1 台ずつ実行します。"}
        各段階は独立した操作で、自動再送はしません。
        {action === "apply" && "正常性確認・保存はこの投入には含みません。"}
        {action === "rollback" &&
          "この Operation が所有する変更だけを戻します。復旧後の正常性確認・保存は別の操作です。"}
        {action.includes("save") &&
          "固定した正常性確認結果と live Config の一致を検証してから保存します。"}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Form
        onSubmit={async (e) => {
          e.preventDefault();
          if (!preview) return;
          setBusy(true);
          setError("");
          try {
            const job = await request(
              `projects/${view.project_id}/${endpoint}-jobs`,
              {
                ...body,
                confirmation: preview.confirmation,
                request_key: preview.request_key,
                password,
                confirm_change_id: isHealth ? view.change_id : phrase,
                enable_secret: useEnable ? enable : "",
              },
            );
            accepted(job.id);
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBastion((v: any) =>
              v ? { ...v, password: "", key_passphrase: "" } : null,
            );
            setPassword("");
            setEnable("");
            setBusy(false);
          }
        }}
      >
        {view.bastion_route && (
          <>
            <Alert
              isInline
              variant="info"
              title={`before の固定踏み台経路：${view.bastion_route}`}
            />
            <BastionConnection
              project={view.project_id}
              scope={view.scope_id}
              request={request}
              value={bastion}
              lockedRoute={view.bastion_route}
              onChange={(v) => {
                reset();
                setBastion(v);
              }}
            />
          </>
        )}
        <FormGroup label="機器ユーザー名">
          <TextInput
            aria-label={`Overlay ${label}の機器ユーザー名`}
            value={username}
            onChange={(_, v) => {
              reset();
              setUsername(v);
            }}
            isDisabled={busy}
            isRequired
          />
        </FormGroup>
        <FormGroup label="機器パスワード（今回だけ）">
          <TextInput
            aria-label={`Overlay ${label}の機器パスワード`}
            type="password"
            autoComplete="off"
            value={password}
            onChange={(_, v) => setPassword(v)}
            isDisabled={busy}
            isRequired
          />
        </FormGroup>
        <FormGroup label="SSH ポート">
          <TextInput
            aria-label={`Overlay ${label}の SSH ポート`}
            type="number"
            min={1}
            max={65535}
            value={port}
            onChange={(_, v) => {
              reset();
              setPort(v);
            }}
            isDisabled={busy || isHealth}
          />
        </FormGroup>
        <Checkbox
          id={`managed-enable-${ident}-${action}`}
          label="enable パスワードを使う"
          isChecked={useEnable}
          isDisabled={busy}
          onChange={(_, v) => {
            reset();
            setUseEnable(v);
            setEnable("");
          }}
        />
        {useEnable && (
          <TextInput
            aria-label={`Overlay ${label}の enable パスワード`}
            type="password"
            value={enable}
            onChange={(_, v) => setEnable(v)}
            isDisabled={busy}
          />
        )}
        <Button
          type="button"
          variant="secondary"
          onClick={() => void prepare()}
          isDisabled={busy || !username.trim()}
        >
          {label}対象と承認を確認
        </Button>
        {preview && (
          <>
            <p>
              {label}対象：{targets.join("、")} ／ Change ID：
              {view.change_id}
            </p>
            {!!preview.hosts?.some(
              (h: any) => h.usage === "dependency-read",
            ) && (
              <Alert isInline variant="info" title="依存確認のみ（排他対象）">
                {preview.hosts
                  .filter((h: any) => h.usage === "dependency-read")
                  .map((h: any) => h.hostname)
                  .join("、")}
                <p>
                  投入直前に Config
                  を読み取り、依存関係の変更がないことを確認します。これらの機器への設定投入・保存は行いません。
                </p>
              </Alert>
            )}
            {!isHealth && (
              <TextInput
                aria-label={`${label}確認の Change ID`}
                value={phrase}
                onChange={(_, v) => setPhrase(v)}
                isDisabled={busy}
                placeholder={view.change_id}
              />
            )}
            <Button
              type="submit"
              variant={isHealth ? "primary" : "danger"}
              isDisabled={
                busy || (!isHealth && phrase !== view.change_id) || !password
              }
            >
              {action === "apply" ? "承認済み Config を投入" : `${label}を実行`}
            </Button>
          </>
        )}
        <details>
          <summary>同等の CLI</summary>
          {view.bastion_route && (
            <p>
              この Operation は Web の踏み台経路で固定されています。CLI
              への実行元切替は未対応です。Web で後続操作を実施してください。
            </p>
          )}
          {cli ? (
            <CliCode code={cli} label={`Overlay ${label}の CLI`} />
          ) : !view.bastion_route ? (
            <p>
              機器ユーザー名と有効な SSH
              ポートを入力してください。対象確認・パスワード入力は CLI
              表示に不要です。
            </p>
          ) : null}
        </details>
      </Form>
    </section>
  );
}
