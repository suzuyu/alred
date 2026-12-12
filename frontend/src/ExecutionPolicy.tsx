import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
export function ExecutionPolicy({
  projectId,
  get,
  change,
}: {
  projectId: string;
  get: (p: string) => Promise<any>;
  change: (p: string, b: object) => Promise<any>;
}) {
  const [value, setValue] = useState<any>(null),
    [allow, setAllow] = useState(false),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    setValue(null);
    setPassword("");
    setError("");
    if (projectId)
      get(`projects/${projectId}/execution-policy`)
        .then((v) => {
          if (live) {
            setValue(v);
            setAllow(v.allow_multi_fabric_collection);
          }
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [projectId]);
  return (
    <section aria-label="Project の収集ポリシー">
      <Title headingLevel="h2">Project の収集ポリシー</Title>
      <p>
        複数 Fabric
        への収集を許可します。閲覧範囲・IAM・ヘッダーの機器アクセス許可は変更しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}{" "}
      {notice && <Alert isInline variant="success" title={notice} />}
      {value && (
        <>
          <Checkbox
            id="multi-fabric-permit"
            label="複数 Fabric の一括収集を許可"
            isChecked={allow}
            isDisabled={busy}
            onChange={(_, v) => setAllow(v)}
          />
          <FormGroup label="収集ポリシーの変更理由" fieldId="execution-reason">
            <TextInput
              id="execution-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
            />
          </FormGroup>
          <FormGroup
            label="収集ポリシー変更用の現在のパスワード"
            fieldId="execution-password"
          >
            <TextInput
              id="execution-password"
              type="password"
              value={password}
              onChange={(_, v) => setPassword(v)}
            />
          </FormGroup>
          <Button
            isDisabled={busy || !password || !reason.trim()}
            onClick={async () => {
              setBusy(true);
              setError("");
              setNotice("");
              try {
                const reply = await change(
                  `projects/${projectId}/execution-policy`,
                  {
                    policy_revision: value.revision,
                    allow_multi_fabric_collection: allow,
                    current_password: password,
                    reason,
                  },
                );
                setValue(reply);
                setNotice(
                  "収集ポリシーを保存しました。実行前の確認はやり直してください。",
                );
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setPassword("");
                setBusy(false);
              }
            }}
          >
            再認証して収集ポリシーを保存
          </Button>
        </>
      )}
    </section>
  );
}
