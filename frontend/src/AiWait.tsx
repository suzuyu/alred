import React, { useState } from "react";
import { Alert, Button } from "@patternfly/react-core";

import type { APIError } from "./api-response";

// Only a turn status or saved answer GET can receive this retry signal.
export function statusDelay(error: unknown, attempts: number) {
  const err = error as APIError;
  return err?.status === 503 &&
    err.code === "WEBUI_STORAGE_UNAVAILABLE" &&
    err.retryAfter === "1" &&
    attempts < 2
    ? (attempts + 1) * 1000
    : 0;
}
export const checkingStatus =
  "管理データが使用中です。質問を再送せず、回答の状態を再確認しています。";

export const transportGuidance: Record<string, string> = {
  AI_CONNECT_FAILED:
    "推論先に接続できませんでした。サーバーの起動状態、接続先とネットワークを確認してください。",
  AI_TLS_FAILED:
    "TLS 接続を確立できませんでした。推論先の証明書とホスト名を確認してください。",
  AI_SEND_UNCERTAIN:
    "送信中に通信が途切れました。推論先に要求が届いたか確認できません。",
  AI_RECEIVE_INTERRUPTED:
    "推論先の応答を最後まで受信できませんでした。推論先の処理記録を確認してください。",
  AI_DNS_FAILED:
    "OpenAI の名前解決に失敗しました。管理者に DNS の確認を依頼してください。",
  AI_DNS_UNSAFE:
    "OpenAI の接続先を確認できません。管理者に DNS と接続経路の確認を依頼してください。",
};

export function transportMessage(result: {
  timing?: Timing;
  usage?: { step: number; state: string; tokens: number; cost: number }[];
  error?: string;
}) {
  const message = transportGuidance[result.error || ""];
  if (!message) return "";
  const { step, phase, inference_ms } = result.timing || {};
  const charge = result.usage?.find((u) => u.step === step);
  const prefix = step ? "推論 " + step + " 回目 ・ " : "";
  const elapsed =
    inference_ms == null ? "" : "（推論開始から " + inference_ms + " ms）";
  const released =
    phase === "unsent" &&
    charge?.state === "confirmed" &&
    charge.tokens === 0 &&
    charge.cost === 0;
  const action = released
    ? step === 1
      ? "質問は送信されていません。予約した利用量を解放しました。"
      : "この回は未送信です。この回の予約だけを解放しました。再実行すると最初の推論からやり直します。"
    : "再送前に利用量と推論先の記録を確認してください。";
  return prefix + message + elapsed + " " + action;
}

export function progressText(timing?: Timing, health = false) {
  if (!timing?.step) return "";
  const stage =
    timing.phase === "waiting"
      ? "応答待ち"
      : timing.phase === "checking"
        ? "応答を確認中"
        : timing.phase === "connecting"
          ? "接続・送信中"
          : "";
  if (!stage) return "";
  const task = timing.guided
    ? timing.step === 1
      ? "資料を選定（最大 5 回）"
      : "追加資料を確認・分析（最大 5 回）"
    : health && timing.step === 1
      ? "Tool Calling"
      : "回答生成";
  return "推論 " + timing.step + " 回目 ・ " + task + " ・ " + stage;
}

export type Timing = {
  guided?: boolean;
  step?: number;
  phase?: string;
  inference_ms?: number;
  output_limit?: number;
  output_max?: number;
  thinking?: string;
  remaining: number | null;
  timeout: number;
  initial: number;
  extensions: number;
  maximum: number;
  selectable: number;
  saved: boolean;
  answer_missing?: boolean;
};
export function TimeChoice({
  value,
  maximum,
  on,
}: {
  value: number;
  maximum: number;
  on: (n: number) => void;
}) {
  return (
    <div className="ai-time">
      <label>
        今回の推論時間（秒）
        <input
          type="number"
          required
          min={1}
          max={maximum}
          value={value || ""}
          onChange={(e) => on(Number(e.target.value))}
        />
      </label>
      <small>1～{maximum} 秒。推論先の設定は変わりません。</small>
      {[300, 600, 900, 1800]
        .filter((n) => n <= maximum)
        .map((n) => (
          <Button
            key={n}
            variant="link"
            size="sm"
            isDisabled={n === value}
            onClick={() => on(n)}
          >
            {n / 60} 分
          </Button>
        ))}
      {!validTime(value, maximum) && (
        <small role="alert">範囲内の整数を指定してください。</small>
      )}
    </div>
  );
}
export function validTime(n: number, max: number) {
  return Number.isInteger(n) && n > 0 && n <= max;
}
export function WaitTimes({
  elapsed,
  timeout,
}: {
  elapsed: number;
  timeout: number;
}) {
  return (
    <>
      <span className="ai-wait-label">
        送信操作から <span className="ai-wait-number">{elapsed}</span> 秒
      </span>
      {" ・ "}
      <span className="ai-wait-label">
        推論上限 <span className="ai-wait-number">{timeout}</span> 秒
      </span>
      （待ち時間を除く）
    </>
  );
}

export function WaitControls({
  timing,
  turn,
  api,
}: {
  timing?: Timing;
  turn: string;
  api: (path: string, body: object) => Promise<any>;
}) {
  const [busy, set] = useState(false),
    [error, fail] = useState("");
  const [changed, updated] = useState<Timing>();
  if (!timing) return null;
  if (changed && changed.timeout > timing.timeout) timing = changed;
  if (timing.remaining == null) return null;
  const left = timing.remaining,
    room = timing.maximum - timing.timeout;
  async function extend(timeout: number) {
    set(true);
    fail("");
    try {
      updated(
        await api("ai/turns/" + turn + "/extend", {
          expected: timing!.timeout,
          timeout,
        }),
      );
      window.dispatchEvent(new Event("alred-activity"));
    } catch (e) {
      fail((e as Error).message);
    } finally {
      set(false);
    }
  }
  return (
    <div className="ai-time">
      <strong className="ai-wait-label">
        残り <span className="ai-wait-number">{left}</span> 秒
      </strong>
      {room > 0 && left > 0 && (
        <>
          <small>上限 {timing.maximum} 秒まで延長可能</small>
          {Array.from(
            new Set([60, 180, 300].map((n) => Math.min(n, room))),
          ).map((n) => (
            <Button
              key={n}
              variant="secondary"
              size="sm"
              isDisabled={busy}
              onClick={() => void extend(timing.timeout + n)}
            >
              ＋{n % 60 ? n + " 秒" : n / 60 + " 分"}
            </Button>
          ))}
        </>
      )}
      {left <= 60 && (
        <Alert
          isInline
          isLiveRegion
          variant={left <= 15 ? "danger" : "warning"}
          title={
            left ? "推論時間の上限が近づいています。" : "終了状態を確認中です。"
          }
        />
      )}
      {error && <span role="alert">{error}</span>}
    </div>
  );
}
