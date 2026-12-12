import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextArea,
  TextInput,
  Title,
  Label,
} from "@patternfly/react-core";

type Request = (path: string, body?: object) => Promise<any>;
export function Verdict({ value }: { value: string }) {
  return (
    <Label
      color={
        value === "PASS" || value === "VERIFIED"
          ? "green"
          : value === "FAIL" || value === "CONFLICT"
            ? "red"
            : value === "WARN" || value === "UNKNOWN"
              ? "orange"
              : "grey"
      }
    >
      {value}
    </Label>
  );
}
const classification: Record<string, string> = {
  pre_existing: "Before から存在",
  regression: "Before から悪化",
  collection_error: "収集・解析不完全",
  improvement: "改善",
  expected_change: "予定した変更",
  unchanged: "変化なし",
};
const checkNames: Record<string, string> = {
  interface_utilization: "インターフェース使用率",
  interface_error_health: "インターフェースエラー増減",
  ntp_health: "NTP 同期",
  cpu_utilization: "CPU 使用率",
  memory_utilization: "メモリー使用率",
  environment_health: "温度・電源・ファン",
  interface_health: "インターフェース状態",
  port_channel_health: "Port-channel 状態",
  collection_complete: "収集の完全性",
  overlay_configuration: "計画と設定の一致",
  overlay_operational: "Overlay の稼働状態",
  overlay_impact: "既存 Overlay への影響",
};
export function Checks({ rows }: { rows: any[] }) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="pf-v6-c-table pf-m-compact" aria-label="判定の詳細">
        <thead>
          <tr>
            {["機器", "確認項目", "判定", "分類", "理由・取得コマンド"].map(
              (x) => (
                <th key={x}>{x}</th>
              ),
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((c, i) => (
            <tr key={i}>
              <td>{c.host}</td>
              <td>
                {checkNames[c.check_id] || c.check_id}
                <br />
                {c.resource}
              </td>
              <td>
                <Verdict value={c.result} />
              </td>
              <td>
                {classification[c.classification] || c.classification || "—"}
              </td>
              <td>
                {c.message}
                <br />
                <small>{c.commands?.join(" / ")}</small>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function AfterReview({
  ident,
  request,
  onChanged,
}: {
  ident: string;
  request: Request;
  onChanged: () => void;
}) {
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [ack, setAck] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let active = true;
    setValue(null);
    setAck(false);
    setError("");
    void request(`jobs/${ident}/after-review`)
      .then((v) => {
        if (active) setValue(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [ident, tick]);
  async function accept() {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/after-review-accept`, {
        confirmation: value.confirmation,
        acknowledged: ack,
        reason,
        current_password: password,
      });
      setTick((t) => t + 1);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <section className="after-review" aria-label="After の判定と設定差分">
      <Title headingLevel="h2">
        {value?.continuation_only
          ? "収束待ちの観測確認・受入"
          : "結果の確認・保存前の承認"}
      </Title>
      <p>
        機器の正常性と、今回の設定変更の確認は別の判定です。FAIL
        を受け入れても元の結果は変更しません。
      </p>
      {value?.continuation_only && (
        <Alert
          isInline
          variant="info"
          title="この観測の受入後、After の収束確認を再開してください。"
        >
          受入は表示中の観測だけに適用します。次の観測に WARN／FAIL
          があれば再確認が必要です。収束期限を超えた観測は引き継ぎません。収束完了後に最終結果を確認してから、保存・終了へ進みます。
        </Alert>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => setTick((t) => t + 1)}
      >
        判定・差分を更新
      </Button>
      {value && (
        <>
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="判定サマリー"
            >
              <thead>
                <tr>
                  <th>確認内容</th>
                  <th>結果</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>機器の正常性</td>
                  <td>
                    <Verdict value={value.health.result} />
                    （FAIL {value.health.counts.fail} / UNKNOWN{" "}
                    {value.health.counts.unknown}）
                  </td>
                </tr>
                {value.stage_assessment && (
                  <tr>
                    <td>承認済みの工程条件との照合</td>
                    <td>
                      {value.stage_assessment.result === "MATCH"
                        ? "計画どおり"
                        : "要確認"}
                      {value.stage_assessment.reason && <p>{value.stage_assessment.reason}</p>}
                    </td>
                  </tr>
                )}
                {Object.entries(value.overlay.sections).map(([k, v]) => (
                  <tr key={k}>
                    <td>
                      {{
                        configuration: "計画と設定の一致",
                        operational: "Overlay の稼働状態",
                        impact: "既存 Overlay への影響",
                      }[k] || k}
                    </td>
                    <td>
                      <Verdict value={String(v)} />
                    </td>
                  </tr>
                ))}
                <tr>
                  <td>VNI 前後差分（フィールド行数）</td>
                  <td>
                    追加 {value.vni.summary.added || 0} / 変更{" "}
                    {value.vni.summary.modified || 0} / 削除{" "}
                    {value.vni.summary.removed || 0} / 競合{" "}
                    {value.vni.summary.conflict || 0} / 不明{" "}
                    {value.vni.summary.unknown || 0}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <details open>
            <summary>機器の正常性：FAIL・UNKNOWN の詳細</summary>
            <Checks
              rows={value.health.checks.filter((c: any) =>
                ["WARN", "FAIL", "UNKNOWN"].includes(c.result),
              )}
            />
          </details>
          <details>
            <summary>機器の正常性：全確認項目</summary>
            <Checks rows={value.health.checks} />
          </details>
          <details>
            <summary>計画と設定の一致・Overlay の稼働・影響：詳細</summary>
            <Checks rows={value.overlay.checks} />
          </details>
          <details>
            <summary>VNI 前後差分の詳細</summary>
            <div style={{ overflowX: "auto" }}>
              <table
                className="pf-v6-c-table pf-m-compact"
                aria-label="VNI 前後差分"
              >
                <thead>
                  <tr>
                    {[
                      "機器",
                      "VNI / VRF",
                      "項目",
                      "差分",
                      "Before",
                      "After",
                    ].map((x) => (
                      <th key={x}>{x}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {value.vni.changes.map((c: any, i: number) => (
                    <tr key={i}>
                      <td>{c.device}</td>
                      <td>
                        {c.vni} / {c.vrf}
                      </td>
                      <td>{c.field}</td>
                      <td>
                        {c.change_type} / {c.status}
                      </td>
                      <td>{JSON.stringify(c.before)}</td>
                      <td>{JSON.stringify(c.after)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
          <details>
            <summary>Config 前後差分（機器別）</summary>
            <p>
              コメント・空行を除いた running Config
              の比較です。機密値は除去します。全行が計画どおりかを自動判定した結果ではありません。予定外の変更がないことを確認してください。
            </p>
            {value.configs.map((c: any) => (
              <details key={c.host}>
                <summary>
                  {c.host}：{c.changed ? "差分あり（要確認）" : "差分なし"}
                </summary>
                {c.truncated && (
                  <p>表示上限に達しました。収集原本も確認してください。</p>
                )}
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {c.diff ||
                    (c.changed
                      ? "機密値除去後の表示差分はありません。"
                      : "差分なし")}
                </pre>
              </details>
            ))}
          </details>
          {!value.closed &&
            value.blocking.map((x: string) => (
              <Alert key={x} isInline variant="warning" title={x} />
            ))}
          {(value.accepted || value.historical_acceptance) && (
            <Alert
              isInline
              variant="info"
              title={
                value.continuation_only
                  ? "この観測の WARN／FAIL を受入済みです。After の収束確認を再開できます。"
                  : "機器状態 WARN／FAIL を受入済みです。元の判定のまま保持します。"
              }
            >
              理由：{(value.accepted || value.historical_acceptance).reason}
            </Alert>
          )}
          {value.reconciliation_required && (
            <Alert
              isInline
              variant="warning"
              title="受入の監査記録が未確定です。元の受入者が理由とパスワードを再入力して照合してください。"
            />
          )}
          {value.all_pass && !value.closed && (
            <Alert
              isInline
              variant="success"
              title="追加承認は不要です。設定保存へ進めます。"
            />
          )}
          {value.can_accept && (
            <>
              <Title headingLevel="h3">機器状態 WARN／FAIL の受入</Title>
              <p>
                設定・差分と FAIL
                の根拠を確認し、許容できる理由を記録してください。再収集後は再確認が必要です。
              </p>
              <Checkbox
                id="after-review-ack"
                label={
                  value.continuation_only
                    ? "WARN／FAIL の根拠と設定差分を確認し、この観測の機器状態を許容して収束確認を再開します"
                    : "WARN／FAIL の根拠と設定差分を確認し、機器状態を許容して保存へ進みます"
                }
                isChecked={ack}
                onChange={(_, v) => setAck(v)}
              />
              <FormGroup label="受入理由" fieldId="after-review-reason">
                <TextArea
                  id="after-review-reason"
                  value={reason}
                  maxLength={500}
                  onChange={(_, v) => setReason(v)}
                />
              </FormGroup>
              <FormGroup
                label="自分の Web ログインパスワード（再認証）"
                fieldId="after-review-password"
              >
                <TextInput
                  id="after-review-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(_, v) => setPassword(v)}
                />
              </FormGroup>
              <Button
                isDisabled={busy || !ack || !reason.trim() || !password}
                onClick={() => void accept()}
              >
                再認証して WARN／FAIL を受け入れる
              </Button>
            </>
          )}
          {value.eligible && !value.can_accept && !value.accepted && (
            <p>
              受入には全設定対象の「正常性 WARN／FAIL
              の確認と受入」権限と、本人確認が必要です。
            </p>
          )}
        </>
      )}
    </section>
  );
}
