import { AuditUsage } from "./AuditUsage";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
export function AuditSettings({
  get,
  change,
  busy,
}: {
  get: (path: string, body?: object) => Promise<any>;
  change: (path: string, body: object, revision?: number) => Promise<any>;
  busy: boolean;
}) {
  const [view, setView] = useState<any>(null),
    [days, setDays] = useState("365"),
    [preview, setPreview] = useState<any>(null),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(true);
  const reload = async () => {
    setLoading(true);
    setPreview(null);
    setPassword("");
    try {
      const v = await get("admin/audit/settings");
      setView(v);
      setDays(String(v.retention_days));
    } catch (e) {
      setView(null);
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    let live = true;
    get("admin/audit/settings")
      .then((v) => {
        if (live) {
          setView(v);
          setDays(String(v.retention_days));
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, []);
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">監査ログの保存設定</Title>
        <p>
          全 Project 共通の監査保持期間です。期限切れの記録は毎時確認し、最大
          1,000 件ずつ区切って整理します。残件は短い間隔で継続し、SQLite
          ファイルが即時縮小するわけではありません。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {notice && <Alert isInline variant="success" title={notice} />}
        <fieldset
          disabled={busy || loading}
          className="account-action-boundary"
        >
          <Button variant="secondary" onClick={reload}>
            監査設定を再取得
          </Button>
          {view && (
            <>
              <AuditUsage key={view.revision} get={get} />
              <p>
                現在: {view.retention_days} 日 / 期限切れ: {view.expired_count}{" "}
                件
              </p>
              <p>
                最終整理: {view.maintenance?.at || "未実施"} / 削除件数:{" "}
                {view.maintenance?.deleted ?? "未実施"}
              </p>
              <Form
                className="account-create"
                onSubmit={async (e) => {
                  e.preventDefault();
                  setError("");
                  setNotice("");
                  try {
                    if (!preview) {
                      setPreview(
                        await get("admin/audit/settings/preview", {
                          retention_days: Number(days),
                        }),
                      );
                      return;
                    }
                    await change(
                      "admin/audit/settings",
                      {
                        revision: preview.revision,
                        confirmation: preview.confirmation,
                        signature: preview.signature,
                        current_password: password,
                        reason,
                      },
                      preview.revision,
                    );
                    setNotice(
                      "保持期間を保存しました。期限切れの記録は次の保守で整理します。",
                    );
                    await reload();
                  } catch (e) {
                    setError((e as Error).message);
                    setPreview(null);
                  } finally {
                    setPassword("");
                  }
                }}
              >
                {!preview ? (
                  <FormGroup label="監査ログの保存日数" isRequired>
                    <TextInput
                      type="number"
                      aria-label="監査ログの保存日数"
                      min={1}
                      max={3650}
                      isRequired
                      value={days}
                      onChange={(_, v) => setDays(v)}
                    />
                  </FormGroup>
                ) : (
                  <>
                    <Alert
                      isInline
                      variant="warning"
                      title={`${preview.retention_days} 日に変更します。確認時点で ${preview.cutoff} より前の ${preview.count} 件が整理対象です。削除済みの記録は復元できません。`}
                    />
                    {preview.pending?.map((p: any, i: number) => (
                      <p key={i}>
                        期限切れとなる syslog 送信待ち: {p.name} / {p.count} 件
                      </p>
                    ))}
                    <FormGroup label="変更理由" isRequired>
                      <TextInput
                        aria-label="変更理由"
                        value={reason}
                        onChange={(_, v) => setReason(v)}
                        isRequired
                        maxLength={500}
                      />
                    </FormGroup>
                    <FormGroup label="自分の現在のパスワード" isRequired>
                      <TextInput
                        aria-label="自分の現在のパスワード"
                        type="password"
                        value={password}
                        autoComplete="current-password"
                        onChange={(_, v) => setPassword(v)}
                        isRequired
                      />
                    </FormGroup>
                  </>
                )}
                <div className="account-toolbar">
                  <Button type="submit">
                    {preview ? "再認証して保持期間を保存" : "整理対象を確認"}
                  </Button>
                  {preview && (
                    <Button
                      variant="secondary"
                      onClick={() => {
                        setPreview(null);
                        setPassword("");
                      }}
                    >
                      入力に戻る
                    </Button>
                  )}
                </div>
              </Form>
            </>
          )}
        </fieldset>
      </CardBody>
    </Card>
  );
}
