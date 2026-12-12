import React, { useId, useState } from "react";
import {
  ActionGroup,
  Alert,
  Button,
  Form,
  FormGroup,
  FormHelperText,
  HelperText,
  HelperTextItem,
  TextArea,
  TextInput,
} from "@patternfly/react-core";
export function ApprovalRequest({
  ident,
  request,
  onChanged,
  mode = "request",
}: {
  mode?: "request" | "rework";
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged: (message: string) => void;
}) {
  const formId = useId();
  const [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function send(action: string) {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/overlay-request`, {
        action,
        reason,
        current_password: password,
      });
      onChanged(
        action === "request"
          ? "承認を申請しました。承認一覧で確認できます。"
          : "差し戻しました。理由を確認して新しい計画を作成してください。",
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <details open={mode === "request"}>
      <summary>{mode === "request" ? "承認を申請する" : "差し戻す"}</summary>
      <p>
        {mode === "request"
          ? "理由を記入して申請すると承認待ちになります。申請者がこの場で承認まで行う必要はありません。"
          : "修正してほしい内容を記入して計画作成者へ差し戻します。変更時は新しい計画を作成してください。"}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}{" "}
      <Form onSubmit={(event) => event.preventDefault()}>
        <FormGroup
          label={mode === "request" ? "承認申請の理由" : "差し戻しの理由"}
          fieldId={`${formId}-reason`}
          isRequired
        >
          <TextArea
            id={`${formId}-reason`}
            aria-describedby={`${formId}-reason-help`}
            isRequired
            maxLength={500}
            value={reason}
            onChange={(_, v) => setReason(v)}
            placeholder="例：セグメント追加の投入内容を確認したため申請します。"
            resizeOrientation="vertical"
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem id={`${formId}-reason-help`}>
                {mode === "request"
                  ? "申請の目的"
                  : "差し戻す理由・修正してほしい点"}
                を入力してください（必須・500 文字以内）。
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        <FormGroup
          label="本人確認（ログイン中のご自身のパスワード）"
          fieldId={`${formId}-password`}
          isRequired
        >
          <TextInput
            id={`${formId}-password`}
            aria-describedby={`${formId}-password-help`}
            isRequired
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(_, v) => setPassword(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem id={`${formId}-password-help`}>
                現在 WebUI
                にログインしているアカウントのパスワードを入力してください。機器の
                SSH パスワードではありません。
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        <ActionGroup>
          <Button
            isDisabled={busy || !reason.trim() || !password}
            onClick={() => void send(mode)}
          >
            {mode === "request" ? "承認を申請" : "差し戻す"}
          </Button>
        </ActionGroup>
      </Form>
    </details>
  );
}
