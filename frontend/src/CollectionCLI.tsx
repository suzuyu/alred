import React, { useEffect, useState } from "react";
import { Alert, Button, FormGroup, TextInput } from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";
export function CollectionCLI({
  project,
  input,
  request,
}: {
  project: string;
  input: any;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [open, setOpen] = useState(false),
    [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [before, setBefore] = useState("");
  const signature = JSON.stringify(input);
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    if (open && project)
      void request(`projects/${project}/collection-cli`, {
        ...JSON.parse(signature),
        cli_before_id: before,
      })
        .then((v) => {
          if (active) setValue(v);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [open, project, signature, before]);
  return (
    <section aria-label="同等 CLI" className="collection-cli">
      <Button
        variant="link"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
      >
        同等の CLI
      </Button>
      {open && (
        <>
          <p>
            入力と対象の確認・SSH
            ホスト鍵の登録・パスワード入力を行う前に表示できます。CLI
            側の設定と接続ポリシーを使用します。
          </p>
          {input.purpose === "after" && (
            <FormGroup
              label="CLI 側の before ID"
              fieldId="collection-cli-before"
            >
              <TextInput
                id="collection-cli-before"
                value={before}
                onChange={(_, v) => setBefore(v)}
              />
            </FormGroup>
          )}
          {!project && <p>Project と Fabric を選択してください。</p>}
          {error && <Alert isInline variant="warning" title={error} />}
          {project && !error && !value && (
            <p role="status">コマンドを作成中…</p>
          )}
          {value && (
            <>
              <p>{value.message}</p>
              {value.cli && (
                <CliCode code={value.cli} label="収集の CLI コマンド" />
              )}
            </>
          )}
          <p>
            通常の CLI 例では --ssh-known-hosts / --runtime-config
            を付けません。Web
            と同じホスト鍵検証・共通ロック・固定入力で再実行するコマンドは、入力確認後に別途表示します。
          </p>
        </>
      )}
    </section>
  );
}
