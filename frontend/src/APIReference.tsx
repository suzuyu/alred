import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

/** Read-only reference, rendered from this server's authenticated OpenAPI. */
export function APIReference({ get }: { get: (path: string) => Promise<any> }) {
  const [spec, setSpec] = useState<any>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [downloading, setDownloading] = useState(false);
  function save(text: string, filename: string, type: string) {
    const url = URL.createObjectURL(new Blob([text], { type }));
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  useEffect(() => {
    let live = true;
    get("openapi.json")
      .then((value) => {
        if (live) setSpec(value);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, []);
  return (
    <section aria-label="API リファレンス">
      <Title headingLevel="h2">API リファレンス</Title>
      <p>
        このサーバーの OpenAPI を表示します。認証 Cookie を使用し、変更要求には
        Origin と X-CSRF-Token が必要です。画面から API の操作は実行しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <p>
        <a href="/api-reference" target="_blank" rel="noopener noreferrer">
          Swagger UI で API 定義を開く（参照専用）
        </a>
      </p>
      {spec && (
        <>
          {(["json", "yaml"] as const).map((format) => (
            <Button
              key={format}
              variant="secondary"
              isDisabled={downloading}
              isLoading={downloading}
              onClick={async () => {
                setDownloading(true);
                setError("");
                try {
                  const reply = await fetch(`/api/v1/openapi.${format}`, {
                    credentials: "same-origin",
                  });
                  if (!reply.ok) {
                    const problem = await reply.json();
                    throw new Error(
                      problem.message || "API 定義を取得できませんでした。",
                    );
                  }
                  // Preserve server numeric bounds without a JavaScript number roundtrip.
                  save(
                    await reply.text(),
                    `alred-openapi.${format}`,
                    `application/${format}`,
                  );
                } catch (error) {
                  setError((error as Error).message);
                } finally {
                  setDownloading(false);
                }
              }}
            >
              OpenAPI {format.toUpperCase()} をダウンロード
            </Button>
          ))}
          <FormGroup label="API を検索（path・method）" fieldId="api-search">
            <TextInput
              id="api-search"
              value={query}
              onChange={(_, value) => setQuery(value)}
            />
          </FormGroup>
          <p>
            OpenAPI {spec.openapi} / version {spec.info?.version}
          </p>
          {Object.entries(spec.paths).flatMap(
            ([path, methods]: [string, any]) =>
              Object.entries(methods)
                .filter(([method]) =>
                  ["get", "post", "put", "patch", "delete"].includes(method),
                )
                .filter(([method]) =>
                  `${method} ${path}`
                    .toLowerCase()
                    .includes(query.toLowerCase()),
                )
                .map(([method, contract]: [string, any]) => (
                  <details key={`${method}:${path}`}>
                    <summary>
                      {method.toUpperCase()} {path}
                    </summary>
                    <p>{contract.summary}</p>
                    <pre style={{ overflowX: "auto", maxHeight: "30rem" }}>
                      {JSON.stringify(contract, null, 2)}
                    </pre>
                  </details>
                )),
          )}
          <details>
            <summary>データ型・共通エラー（schemas）</summary>
            <pre style={{ overflowX: "auto", maxHeight: "30rem" }}>
              {JSON.stringify(spec.components?.schemas, null, 2)}
            </pre>
          </details>
        </>
      )}
    </section>
  );
}
