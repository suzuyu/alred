declare const __ALRED_UI_API_CONTRACT__: string;
export const apiContract = __ALRED_UI_API_CONTRACT__;
export type APIError = Error & {
  code?: string;
  status?: number;
  retryAfter?: string | null;
};

export async function readAPIResponse(response: Response) {
  const requestId = response.headers.get("X-Request-ID");
  const diagnostic = (code: string) =>
    ` [HTTP ${response.status} / ${code}${requestId ? ` / request_id: ${requestId}` : ""}]`;
  const contract = response.headers.get("X-Alred-UI-Contract");
  if (contract !== apiContract) {
    // A transport-level 400 may precede the application's version check.
    // Reject the response without parsing its body or asserting a mismatch.
    const unconfirmed = !contract && response.status === 400;
    const code = unconfirmed
      ? "WEBUI_UI_CONTRACT_UNCONFIRMED"
      : "WEBUI_UI_VERSION_MISMATCH";
    const message = unconfirmed
      ? "応答に WebUI の識別情報がなく、画面とサーバーの更新状態を確認できませんでした。"
      : (contract
          ? "画面とサーバーの更新状態が一致しません。"
          : "応答に WebUI の識別情報がありません。") +
        "実行中の処理がないことを確認後、同じ起動場所・オプションで WebUI を再起動し、画面を再読み込みしてください。";
    throw Object.assign(
      new Error(message + diagnostic(code)),
      { code, status: response.status },
    );
  }
  let data;
  try {
    data = await response.json();
  } catch {
    const code = "WEBUI_RESPONSE_INVALID";
    throw Object.assign(
      new Error(
        "サーバーの応答形式を確認できません。接続先とサーバーログを確認してください。" +
          diagnostic(code),
      ),
      { code, status: response.status },
    );
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    const code = "WEBUI_RESPONSE_INVALID";
    throw Object.assign(
      new Error("サーバーの応答形式を確認できません。" + diagnostic(code)),
      { code, status: response.status },
    );
  }
  if (!response.ok) {
    const code = typeof data.code === "string" ? data.code : "WEBUI_HTTP_ERROR";
    const message =
      typeof data.message === "string"
        ? data.message
        : "サーバーが要求を受け付けませんでした。接続先と更新状態を確認してください。";
    throw Object.assign(new Error(message + diagnostic(code)), {
      code,
      status: response.status,
      retryAfter: response.headers.get("Retry-After"),
    });
  }
  return data;
}
