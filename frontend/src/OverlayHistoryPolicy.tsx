import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  TextInput,
} from "@patternfly/react-core";
export function OverlayHistoryPolicy({
  request,
  change,
}: {
  request: (p: string) => Promise<any>;
  change: (p: string, b: object) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [days, setDays] = useState("365"),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false);
  async function load() {
    try {
      const v = await request("admin/overlay-history-policy");
      setData(v);
      setDays(String(v.minimum_days));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  async function save() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const v = await change("admin/overlay-history-policy", {
        minimum_days: Number(days),
        confirmation: data.confirmation,
        current_password: password,
        reason,
      });
      setNotice(v.message);
      setReason("");
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h2">作業実績の保持</Title>
        <p>
          Overlay 作業実績の最低保持期間です。0
          は無期限。期間経過後も原本・承認根拠・比較用ログを自動削除しません。未完了・結果不明・未解決の作業は保護します。収集
          Operation の圧縮・削除設定とは別です。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {notice && <Alert isInline variant="info" title={notice} />}
        <label htmlFor="work-history-days">作業実績の最低保持日数</label>
        <TextInput
          id="work-history-days"
          type="number"
          min={0}
          max={3650}
          value={days}
          isDisabled={busy || !data}
          onChange={(_, v) => setDays(v)}
        />
        <label htmlFor="work-history-reason">保持設定の変更理由</label>
        <TextInput
          id="work-history-reason"
          value={reason}
          isDisabled={busy || !data}
          onChange={(_, v) => setReason(v)}
        />
        <label htmlFor="work-history-password">
          保持設定の再認証パスワード
        </label>
        <TextInput
          id="work-history-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={busy || !data}
          onChange={(_, v) => setPassword(v)}
        />
        <Button
          onClick={() => void save()}
          isDisabled={
            busy ||
            !data ||
            !password ||
            !reason.trim() ||
            days === "" ||
            !Number.isInteger(Number(days)) ||
            Number(days) < 0 ||
            Number(days) > 3650
          }
        >
          作業実績の保持設定を保存
        </Button>
      </CardBody>
    </Card>
  );
}
