import { LogComparison } from "./LogComparison";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { workDate } from "./overlayWorkNavigation";
import { Checks, Verdict } from "./AfterReview";

type Request = (path: string, body?: object) => Promise<any>;
export function RollbackReview({
  ident,
  request,
  onChanged,
  saveAction,
  allowClose,
}: {
  ident: string;
  request: Request;
  onChanged: () => void;
  saveAction: React.ReactNode;
  allowClose: boolean;
}) {
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState("");
  const [tick, setTick] = useState(0),
    [busy, setBusy] = useState(false);
  const [ack, setAck] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [mode, setMode] = useState("without-save"),
    [host, setHost] = useState(""),
    [command, setCommand] = useState("");
  const [log, setLog] = useState<any>(null);
  const [observationAck, setObservationAck] = useState(false),
    [observationReason, setObservationReason] = useState(""),
    [observationPassword, setObservationPassword] = useState("");
  useEffect(() => {
    let live = true;
    setValue(null);
    setAck(false);
    setObservationAck(false);
    setObservationPassword("");
    setLog(null);
    setError("");
    void request(`jobs/${ident}/rollback-review`)
      .then((v) => {
        if (live) {
          setValue(v);
          setHost(v.log_sources[0]?.host || "");
          setCommand("");
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [ident, tick]);
  async function compare(offset = 0) {
    setBusy(true);
    setError("");
    setLog(null);
    try {
      setLog(
        await request(
          `jobs/${ident}/rollback-log-comparison?host=${encodeURIComponent(host)}&command=${encodeURIComponent(command)}&offset=${offset}`,
        ),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function finish() {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/rollback-close`, {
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
  async function acceptObservation() {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/rollback-observation-accept`, {
        confirmation: value.observation.confirmation,
        acknowledged: observationAck,
        reason: observationReason,
        current_password: observationPassword,
      });
      setTick((t) => t + 1);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setObservationPassword("");
    }
  }
  return (
    <section aria-label="切り戻し結果・Before 比較・終了">
      <Title headingLevel="h2">切り戻し結果・Before 比較・終了</Title>
      <p>
        Config
        の復元と機器の正常性は別の判定です。保存済みの同じ収集世代を比較します。現在の機器状態を示すものではありません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => setTick((t) => t + 1)}
      >
        切り戻し結果を更新
      </Button>
      {value && (
        <>
          {value.artifacts?.rollback_restoration_window && !value.blocking?.length && (
            <Alert isInline variant="info" title="別承認による切り戻し後の復元確認">
              投入後の判定は期限超過（TIMEOUT）です。復元確認では観測期限を 90 分とし、
              独立した 2 回の観測で経路・FIB・通信を照合しました。
            </Alert>
          )}
          <p>
            取得日時（JST+9） Before：{workDate(value.before_at)} ／
            切り戻し後：{workDate(value.restored_at)}
          </p>
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="切り戻し判定サマリー"
            >
              <thead>
                <tr>
                  <th>機器</th>
                  <th>Config 復元一致</th>
                  <th>Overlay 設定復元一致</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(value.devices).map(([h, d]: [string, any]) => (
                  <tr key={h}>
                    <td>{h}</td>
                    <td>
                      <Verdict value={d.raw_config_equal ? "PASS" : "FAIL"} />
                    </td>
                    <td>
                      <Verdict
                        value={d.semantic_config_equal ? "PASS" : "FAIL"}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            機器正常性：
            <Verdict value={value.health.result} /> ／ 切り戻し Config 保存：
            {value.saved ? "全台成功" : "未実施または未成功"}
          </p>
          <details open>
            <summary>正常性の非 PASS 項目と理由（Before との比較）</summary>
            <Checks
              rows={value.health.checks.filter((c: any) =>
                ["WARN", "FAIL", "UNKNOWN"].includes(c.result),
              )}
            />
          </details>
          <details>
            <summary>正常性の全確認項目</summary>
            <Checks rows={value.health.checks} />
          </details>
          {value.observation && !value.observation.complete && (
            <section aria-label="切り戻し観測の WARN／FAIL 受入">
              <Title headingLevel="h3">この観測の WARN／FAIL の確認</Title>
              <p>
                取得済みのこの結果だけを受け入れます。受入後に切り戻し後の正常性確認を再実行してください。
                新しい観測の FAIL、Config・経路・FIB
                の不整合は免除しません。設定の再投入・保存・作業終了は実施しません。
              </p>
              {value.observation.expired ? (
                <Alert
                  isInline
                  variant="warning"
                  title="収束確認の有効時間を過ぎました。切り戻し後の正常性確認を再実行してください。"
                />
              ) : value.observation.accepted ? (
                <Alert
                  isInline
                  variant="info"
                  title="この観測は受入済みです。切り戻し後の正常性確認を再実行すると収束確認を続けます。"
                />
              ) : value.observation.can_accept ? (
                <>
                  <Checkbox
                    id="rollback-observation-ack"
                    label="この観測の WARN／FAIL の根拠を確認しました"
                    isChecked={observationAck}
                    onChange={(_, checked) => setObservationAck(checked)}
                  />
                  <FormGroup
                    label="この観測を受け入れる理由"
                    fieldId="rollback-observation-reason"
                    isRequired
                  >
                    <TextArea
                      id="rollback-observation-reason"
                      value={observationReason}
                      maxLength={500}
                      onChange={(_, text) => setObservationReason(text)}
                    />
                  </FormGroup>
                  <FormGroup
                    label="自分の Web ログインパスワード（観測受入の再認証）"
                    fieldId="rollback-observation-password"
                    isRequired
                  >
                    <TextInput
                      id="rollback-observation-password"
                      type="password"
                      autoComplete="current-password"
                      value={observationPassword}
                      onChange={(_, text) => setObservationPassword(text)}
                    />
                  </FormGroup>
                  <Button
                    isDisabled={
                      busy ||
                      !observationAck ||
                      !observationReason.trim() ||
                      !observationPassword
                    }
                    onClick={() => void acceptObservation()}
                  >
                    この観測の WARN／FAIL を受け入れる
                  </Button>
                </>
              ) : (
                <Alert
                  isInline
                  variant="warning"
                  title="受入条件または正常性 WARN／FAIL の確認と受入の権限を満たしていません。判定根拠を確認してください。"
                />
              )}
            </section>
          )}
          <details open>
            <summary>Before と切り戻し後の Config 差分</summary>
            <p>
              コメント・空行などの可変情報を除いた比較です。機密値は除去して表示します。
            </p>
            {value.configs.map((c: any) => (
              <details key={c.host}>
                <summary>
                  {c.host}：{c.changed ? "差分あり" : "差分なし"}
                </summary>
                {c.truncated && <p>表示上限に達しました。</p>}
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
          <details>
            <summary>事前ログと切り戻し後ログの比較</summary>
            <FormGroup label="比較する機器" fieldId="rollback-log-host">
              <select
                id="rollback-log-host"
                value={host}
                onChange={(e) => {
                  setHost(e.target.value);
                  setCommand("");
                  setLog(null);
                }}
              >
                {Array.from(
                  new Set<string>(value.log_sources.map((x: any) => x.host)),
                ).map((h) => (
                  <option key={h}>{h}</option>
                ))}
              </select>
            </FormGroup>
            <FormGroup label="比較するコマンド" fieldId="rollback-log-command">
              <select
                id="rollback-log-command"
                value={command}
                onChange={(e) => {
                  setCommand(e.target.value);
                  setLog(null);
                }}
              >
                <option value="">選択してください</option>
                <option value="__all__">機器の全コマンド</option>
                {value.log_sources
                  .filter((x: any) => x.host === host)
                  .map((x: any) => (
                    <option key={x.command} value={x.command}>
                      {x.command}
                      {!x.before || !x.restored ? "（片側未取得）" : ""}
                    </option>
                  ))}
              </select>
            </FormGroup>
            <Button
              isDisabled={busy || !host || !command}
              onClick={() => void compare()}
            >
              ログを比較
            </Button>
            {log && (
              <>
                <LogComparison
                  value={log.comparison}
                  onPage={(offset) => void compare(offset)}
                  rightLabel="切り戻し後"
                />
                {!!log.missing.length && (
                  <Alert
                    isInline
                    variant="warning"
                    title="片側の取得済みログがありません。差分なしとは判定できません。"
                  />
                )}
                {log.truncated && (
                  <Alert
                    isInline
                    variant="warning"
                    title="表示上限に達しました。収集原本も確認してください。"
                  />
                )}
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {log.diff ||
                    (log.missing.length ? "比較できません" : "表示差分なし")}
                </pre>
                <details>
                  <summary>Before のログ</summary>
                  <pre
                    style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                  >
                    {log.before}
                  </pre>
                </details>
                <details>
                  <summary>切り戻し後のログ</summary>
                  <pre
                    style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                  >
                    {log.restored}
                  </pre>
                </details>
              </>
            )}
          </details>
          {value.blocking.map((x: string) => (
            <Alert key={x} isInline variant="warning" title={x} />
          ))}
          {value.closure ? (
            <Alert
              isInline
              variant={value.closure.unresolved ? "warning" : "success"}
              title={
                value.closure.unresolved
                  ? "未解決事項を残して作業終了を記録済みです"
                  : "切り戻しの作業終了を記録済みです"
              }
            >
              保存：{value.closure.saved ? "成功" : "実施せず"} ／ 理由：
              {value.closure.reason}。
              {value.released
                ? "変更排他は返却済みです。"
                : "排他返却が未完了の場合は下から再試行できます。"}
            </Alert>
          ) : (
            <>
              <Title headingLevel="h3">終了方法</Title>
              <FormGroup label="保存の選択" fieldId="rollback-close-mode">
                <select
                  id="rollback-close-mode"
                  value={mode}
                  onChange={(e) => {
                    setMode(e.target.value);
                    setAck(false);
                  }}
                >
                  <option value="without-save">保存せず終了</option>
                  <option value="save">
                    保存して終了（保存結果を確認して終了）
                  </option>
                </select>
              </FormGroup>
              {mode === "save" && !value.saved && (
                <>
                  <p>
                    下の保存操作で機器認証・事前確認を実施します。保存成功後に終了を確認してください。FAIL／UNKNOWN
                    のまま保存はできません。
                  </p>
                  {saveAction}
                </>
              )}
              {mode === "without-save" && value.apply_saved && !value.saved && (
                <Alert
                  isInline
                  variant="warning"
                  title="投入後の設定保存記録があります。startup Config が切り戻し前の状態で残る可能性を確認してください。"
                />
              )}
              {value.unresolved && (
                <Alert
                  isInline
                  variant="warning"
                  title={
                    value.saved
                      ? "保存は成功しています。正常性に残る警告などは保持して終了します。"
                      : "正常性に未解決事項があります。保存せず、未解決事項を記録した終了として扱います。元の FAIL／UNKNOWN は保持します。"
                  }
                />
              )}
            </>
          )}
          {allowClose &&
            !value.released &&
            value.can_close &&
            (value.closure || mode === "without-save" || value.saved) && (
              <>
                <Checkbox
                  id="rollback-close-ack"
                  label="Config 復元・正常性・ログ差分・保存有無を確認し、この作業を終了します"
                  isChecked={ack}
                  onChange={(_, v) => setAck(v)}
                />
                <FormGroup
                  label="終了理由・残課題"
                  fieldId="rollback-close-reason"
                >
                  <TextArea
                    id="rollback-close-reason"
                    value={reason}
                    maxLength={500}
                    onChange={(_, v) => setReason(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="自分の Web ログインパスワード（再認証）"
                  fieldId="rollback-close-password"
                >
                  <TextInput
                    id="rollback-close-password"
                    type="password"
                    autoComplete="current-password"
                    value={password}
                    onChange={(_, v) => setPassword(v)}
                  />
                </FormGroup>
                <Button
                  isDisabled={busy || !ack || !reason.trim() || !password}
                  onClick={() => void finish()}
                >
                  {value.closure
                    ? "終了確認・排他返却を再試行"
                    : value.unresolved
                      ? "未解決事項を残して終了・排他返却"
                      : "作業を終了・排他返却"}
                </Button>
              </>
            )}
        </>
      )}
    </section>
  );
}
