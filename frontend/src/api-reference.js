/* Same-origin, authenticated, read-only API reference; no external validator. */
async function openReference() {
  const status = document.getElementById("api-status");
  try {
    const response = await fetch("/api/v1/openapi.json", {
      credentials: "same-origin",
      cache: "no-store",
    });
    if (!response.ok) {
      throw new Error(
        response.status === 401 || response.status === 403
          ? "ログイン状態を確認できません。alred に戻って再ログインしてください。"
          : "API 定義を取得できませんでした。alred に戻って状態を確認してください。",
      );
    }
    window.SwaggerUIBundle({
      spec: await response.json(),
      dom_id: "#swagger-ui",
      layout: "BaseLayout",
      deepLinking: true,
      docExpansion: "none",
      filter: true,
      defaultModelsExpandDepth: -1,
      syntaxHighlight: false,
      validatorUrl: null,
      queryConfigEnabled: false,
      persistAuthorization: false,
      supportedSubmitMethods: [],
      tryItOutEnabled: false,
      requestInterceptor: () => {
        throw new Error("このリファレンスから API は実行できません。");
      },
      plugins: [() => ({ wrapComponents: { authorizeBtn: () => () => null } })],
      onComplete: () => {
        status.textContent =
          "参照専用です。パラメーター・データ型は各 API を開いて確認できます。";
      },
    });
  } catch (error) {
    status.textContent =
      error.message || "API リファレンスを表示できませんでした。";
  }
}
void openReference();
