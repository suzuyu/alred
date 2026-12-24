import React from "react";
import { Button } from "@patternfly/react-core";
import type { Timing } from "./AiWait";

export type Generation = {
  output_max: number;
  defaults: Record<string, number>;
  auto_off: string[];
  thinking: string;
  selectable: boolean;
};
export type Choice = {
  output_limit?: number;
  thinking?: "auto" | "off" | "server";
};

export function validOutput(g: Generation | undefined, value: Choice) {
  const n = value.output_limit;
  return (
    n === undefined ||
    (!!g && Number.isInteger(n) && n > 0 && n <= g.output_max)
  );
}
function effort(value: string) {
  return value === "none"
    ? "オフを要求"
    : value === "default"
      ? "推論先に任せる"
      : value;
}

export function OutputChoice({
  generation: g,
  purpose,
  value,
  on,
}: {
  generation?: Generation;
  purpose: string;
  value: Choice;
  on: (x: Choice) => void;
}) {
  if (!g) return null;
  const limit = value.output_limit ?? g.defaults[purpose];
  const auto = g.auto_off.includes(purpose) ? "none" : g.thinking;
  const thinking =
    value.thinking === "server"
      ? "default"
      : value.thinking === "off"
        ? "none"
        : auto;
  return (
    <details className="ai-output">
      <summary>
        今回の出力 {limit.toLocaleString("ja-JP")} tokens ・ Thinking{" "}
        {effort(thinking)}
      </summary>
      <div className="ai-time">
        <label>
          今回の最大出力（tokens）
          <input
            type="number"
            min={1}
            max={g.output_max}
            value={limit || ""}
            onChange={(e) =>
              on({ ...value, output_limit: Number(e.target.value) })
            }
          />
        </label>
        <Button variant="link" size="sm" onClick={() => on({})}>
          用途別の既定に戻す
        </Button>
      </div>
      <small>
        1 回あたり 1～{g.output_max.toLocaleString("ja-JP")}{" "}
        tokens。推論分を含みます。増やすと利用枠の予約も増えます。
      </small>
      {!validOutput(g, value) && (
        <small role="alert">範囲内の整数を指定してください。</small>
      )}
      {g.selectable && (
        <label>
          今回の Thinking
          <select
            value={value.thinking ?? "auto"}
            onChange={(e) =>
              on({ ...value, thinking: e.target.value as Choice["thinking"] })
            }
          >
            <option value="auto">自動（{effort(auto)}）</option>
            <option value="server">推論先に任せる</option>
            <option value="off">オフを要求</option>
          </select>
        </label>
      )}
    </details>
  );
}

export function OutputSummary({
  preview: p,
}: {
  preview: { output_limit: number; thinking: string };
}) {
  return (
    <small>
      推論 1 回の出力上限 {p.output_limit.toLocaleString("ja-JP")} tokens ・
      Thinking {effort(p.thinking)}（実際の動作は推論先によります）
    </small>
  );
}

export type RetryChange = "increase" | "off";
export function again(
  t?: Timing,
  g?: Generation,
  change?: RetryChange,
): Choice {
  if (!t?.output_limit || !g) return {};
  const limit = Math.min(
    g.output_max,
    t.output_limit * (change === "increase" ? 2 : 1),
  );
  return {
    output_limit: limit,
    thinking: g.selectable
      ? change === "off" || t.thinking === "none"
        ? "off"
        : "server"
      : "auto",
  };
}

export function OutputRetry({
  timing: t,
  generation,
  usage,
  disabled,
  on,
}: {
  timing?: Timing;
  generation?: Generation;
  usage?: {
    step: number;
    finish_reason?: string | null;
    output?: number | null;
    reasoning_tokens?: number;
  }[];
  disabled?: boolean;
  on: (change: RetryChange) => void;
}) {
  if (!t?.output_limit || !t.output_max) return null;
  const clipped = usage?.find(
    (u) => u.finish_reason === "length" && u.step === t.step,
  );
  const output = clipped?.output;
  const reasoning = clipped?.reasoning_tokens;
  const canDisable = generation?.selectable && t.thinking === "default";
  return (
    <>
      <small>
        前回の出力上限 {t.output_limit.toLocaleString("ja-JP")} ／ モデル上限{" "}
        {t.output_max.toLocaleString("ja-JP")} tokens
      </small>
      {clipped &&
        output != null &&
        reasoning != null &&
        reasoning > 0 &&
        reasoning <= output && (
          <small>
            推論 {clipped.step} 回目の出力 {output.toLocaleString("ja-JP")}{" "}
            tokens のうち、Thinking に {reasoning.toLocaleString("ja-JP")}{" "}
            tokens、回答・ツール等に{" "}
            {(output - reasoning).toLocaleString("ja-JP")} tokens
            を使用しました。
            {t.thinking === "none" &&
              "オフを要求済みです。推論先の設定を確認してください。"}
          </small>
        )}
      {t.guided && <small>再実行すると資料の選定からやり直します。</small>}
      {canDisable && (
        <Button isDisabled={disabled} onClick={() => on("off")}>
          Thinking オフを要求して再確認
        </Button>
      )}
      {t.output_limit < t.output_max ? (
        <Button isDisabled={disabled} onClick={() => on("increase")}>
          出力上限を増やして再確認
        </Button>
      ) : (
        <small>
          {canDisable
            ? "今回だけ同じ出力枠でオフを要求します。実際の動作は推論先によります。"
            : "質問を絞るか、管理者にモデルの最大出力の変更をご相談ください。"}
        </small>
      )}
    </>
  );
}

export function breakdown(u: {
  input?: number | null;
  output?: number | null;
  reasoning_tokens?: number;
}) {
  if (u.input == null || u.output == null) return "";
  const n = u.reasoning_tokens;
  return (
    "入力 " +
    u.input +
    " ・ 出力 " +
    u.output +
    (n === undefined
      ? "（推論の内訳は未通知）"
      : "（推論 " + n + " ・ 回答・ツール等 " + (u.output - n) + "）") +
    " tokens"
  );
}
