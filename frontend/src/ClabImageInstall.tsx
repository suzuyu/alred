import React, { useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { InlineJob, CliCode } from "./OfflineAnalysis";

type Request = (path: string, body?: object) => Promise<any>;

export function ClabImageInstall({
  previewJob,
  value,
  request,
  manage,
  local,
  project,
}: {
  previewJob: string;
  value: any;
  request: Request;
  manage: Request;
  local: boolean;
  project: string;
}) {
  const [ack, setAck] = useState(false),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false),
    [job, setJob] = useState(""),
    [observation, setObservation] = useState(""),
    [error, setError] = useState("");
  const [connection, setConnection] = useState<any>(null);
  if (!["READY", "ALREADY_PRESENT"].includes(value.data.plan.state))
    return null;
  async function run(action: "load" | "observe") {
    setBusy(true);
    setError("");
    try {
      const result = await manage("admin/image-load-jobs", {
        source_job: action === "load" ? previewJob : job,
        action,
        bastion: local ? null : connection,
        confirmation: action === "load" ? value.data.plan.confirmation : null,
        acknowledge_image_load: action === "load" && ack,
        current_password: password,
        reason,
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      if (action === "load") setJob(result.id);
      else setObservation(result.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
      setPassword("");
      setConnection((v: any) => v ? { ...v, password: "", key_passphrase: "" } : null);
    }
  }
  return (
    <section aria-label="固定 Image の明示導入">
      <Title headingLevel="h3">確認した Image を実行サーバーへ導入</Title>
      <p>
        {value.data.plan.server.id} の Docker daemon に{" "}
        {value.data.plan.artifact.reference} を導入します。既存 TAG
        が別の内容を参照していた場合は上書きしません。既存 container の再起動や
        Lab の起動は行いません。
      </p>
      <p>
        確認は 5
        分間有効です。登録・TAG・daemon・容量を実行直前に再確認します。結果不明の場合は再送せず、下の照会と「実行・ロック管理」で確認してください。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {!local && (
        <BastionConnection project={project} scope="" request={request} value={connection} onChange={setConnection}
          purpose="server" disabled={busy} lockedRoute={value.data.ssh_server?.route_id}
          labelOverride="Image 導入先 SSH"
          routesPath={`admin/clab-server-routes?server_id=${encodeURIComponent(value.data.plan.server.id)}&project_id=${encodeURIComponent(project)}`} />
      )}
      <Checkbox
        id="image-load-ack"
        label="導入先・Image ID・容量を確認し、この Docker daemon の Image 変更を許可します"
        isChecked={ack}
        onChange={(_, v) => setAck(v)}
        isDisabled={busy || !!job}
      />
      <FormGroup
        label="Image 導入・照会の再認証パスワード"
        fieldId="image-load-password"
      >
        <TextInput
          id="image-load-password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(_, v) => setPassword(v)}
          isDisabled={busy}
        />
      </FormGroup>
      <FormGroup label="Image 導入・照会の理由" fieldId="image-load-reason">
        <TextInput
          id="image-load-reason"
          value={reason}
          onChange={(_, v) => setReason(v)}
          maxLength={500}
          isDisabled={busy}
        />
      </FormGroup>
      <Button
        isLoading={busy}
        isDisabled={busy || !!job || !ack || !password || !reason.trim() || (!local && (!connection || (connection.method === "runtime-password" ? !connection.username || !connection.password : false)))}
        onClick={() => void run("load")}
      >
        確認した Image を導入
      </Button>
      {job && (
        <>
          <InlineJob ident={job} request={request} />
          <Button
            variant="secondary"
            isDisabled={busy || !password || !reason.trim() || (!local && (!connection || (connection.method === "runtime-password" ? !connection.username || !connection.password : false)))}
            onClick={() => void run("observe")}
          >
            導入済み Image を再照会（再送なし）
          </Button>
          <p>
            照会は停止・完了した元 job にだけ実施できます。Image
            の現在の一致を確認しても、失敗した応答や lock／hold
            を自動で変更しません。
          </p>
        </>
      )}
      {observation && <InlineJob ident={observation} request={request} />}
    </section>
  );
}

export function ClabImageInstallResult({ value }: { value: any }) {
  const result = value.data,
    plan = result.request.plan;
  const labels: Record<string, string> = {
    IMAGE_PRESENT_VERIFIED: "固定 Image の現在の一致を確認",
    VERIFICATION_MISMATCH: "導入後の Image が固定内容と不一致",
    STATE_UNKNOWN: "導入応答が不明・要確認",
    LOAD_FAILED: "load 応答が失敗",
    AWAITING_VERIFICATION: "load 応答を取得・内容確認待ち",
    ACCEPTED: "未送信",
  };
  const acknowledged = result.reply === null || result.reply.returncode === 0;
  return (
    <section aria-label="Image 導入・照会の結果">
      <Title headingLevel="h2">Image 導入・照会の結果</Title>
      <Alert
        isInline
        variant={
          result.state === "IMAGE_PRESENT_VERIFIED" && acknowledged
            ? "success"
            : "warning"
        }
        title={labels[result.state] || result.state}
      >
        現在の Image 内容と load の応答は別々に記録します。Lab
        の起動・正常性や機器アクセス許可を意味しません。
      </Alert>
      <dl>
        <dt>実行サーバー</dt>
        <dd>{plan.server.id}</dd>
        <dt>Image / TAG</dt>
        <dd>{plan.artifact.reference}</dd>
        <dt>固定 Image ID</dt>
        <dd style={{ overflowWrap: "anywhere" }}>{plan.artifact.image_id}</dd>
        <dt>Platform</dt>
        <dd>{plan.artifact.platform}</dd>
        <dt>attempt ID</dt>
        <dd>{result.attempt_id}</dd>
        <dt>load 送信</dt>
        <dd>
          {result.intent
            ? "送信前 intent を記録済み"
            : "未送信（同一 Image の導入は不要）"}
        </dd>
        <dt>load の応答</dt>
        <dd>
          {result.reply
            ? result.reply.returncode === null
              ? "不明・再送禁止"
              : `exit ${result.reply.returncode}`
            : "load は行っていません"}
        </dd>
        <dt>観測回数</dt>
        <dd>{result.observations.length}</dd>
      </dl>
      {result.lock_state_unchanged && (
        <Alert
          isInline
          variant={result.lock_retained ? "warning" : "info"}
          title="この照会では lock／hold を解除しません"
        >
          実行・ロック管理で owner の停止と実際の daemon
          状態を確認してから、明示的に復旧してください。
        </Alert>
      )}
      {!value.cli && result.request.context?.ssh_server?.origin === "web" && (
        <Alert isInline variant="info" title="この SSH attempt は Web の実行元に固定されています">
          CLI へ引き継いで再実行できません。CLI で導入する場合は、CLI で新規の導入前確認と別 attempt を作成してください。
        </Alert>
      )}
      {value.cli && (
        <details>
          <summary>同等の CLI</summary>
          <CliCode code={value.cli} label="Image 導入・照会の同等 CLI" />
          <p>
            導入の CLI は同じ attempt を示します。実行済み attempt
            は再送を拒否します。新しい導入は、新規確認と別 attempt
            で明示的に実施してください。
          </p>
        </details>
      )}
    </section>
  );
}
