import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
export type IPLock = { ip: string; until_at: number; expires_at: string };
export type IPList = {
  items: IPLock[];
  total: number;
  offset: number;
  limit: number;
};
export type IPRelease = {
  ip: string;
  until_at: number;
  reason: string;
  current_password: string;
};
export function IPLocks({
  load,
  release,
}: {
  load: (offset: number) => Promise<IPList>;
  release: (body: IPRelease) => Promise<void>;
}) {
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState<IPList | null>(null),
    [offset, setOffset] = useState(0),
    [revision, setRevision] = useState(0);
  const [target, setTarget] = useState<IPLock | null>(null),
    [reason, setReason] = useState(""),
    [current, setCurrent] = useState("");
  const [checked, setChecked] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  useEffect(() => {
    let live = true;
    setData(null);
    setLoading(true);
    load(offset)
      .then((d) => {
        if (live) setData(d);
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
  }, [offset, revision]);
  const refresh = () => {
    setTarget(null);
    setCurrent("");
    setReason("");
    setChecked(false);
    setRevision((r) => r + 1);
  };
  return (
    <section aria-label="接続元 IP 制限">
      <Title headingLevel="h3" size="lg">
        接続元 IP 制限
      </Title>
      <p>
        IP ごとの認証制限です。SSH トンネル・NAT では複数人が同じ IP
        に見えます。制限中の IP からの再認証はできません。
      </p>
      {error && <Alert variant="danger" title={error} isInline />}
      {notice && <Alert variant="success" title={notice} isInline />}
      {!target ? (
        <>
          <Button
            variant="secondary"
            onClick={() => {
              setError("");
              refresh();
            }}
          >
            IP 制限を更新
          </Button>
          {data ? (
            <>
              <div className="account-table-scroll">
                <table className="account-table">
                  <thead>
                    <tr>
                      <th>接続元 IP</th>
                      <th>制限期限（UTC）</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((lock) => (
                      <tr key={lock.ip}>
                        <th scope="row">{lock.ip}</th>
                        <td>{lock.expires_at}</td>
                        <td>
                          <Button
                            variant="secondary"
                            onClick={() => {
                              setTarget(lock);
                              setError("");
                              setNotice("");
                            }}
                          >
                            解除
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!data.total && <p>制限中の接続元 IP はありません。</p>}
              {data.total > 25 && (
                <div className="account-toolbar">
                  <Button
                    isDisabled={offset === 0}
                    onClick={() => setOffset(Math.max(0, offset - 25))}
                  >
                    IP 前へ
                  </Button>
                  <span>
                    {offset + 1}–{Math.min(offset + 25, data.total)} /{" "}
                    {data.total}
                  </span>
                  <Button
                    isDisabled={offset + 25 >= data.total}
                    onClick={() => setOffset(offset + 25)}
                  >
                    IP 次へ
                  </Button>
                </div>
              )}
            </>
          ) : loading ? (
            <p role="status">読み込み中…</p>
          ) : null}
        </>
      ) : (
        <Form
          className="account-create"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!checked || !reason.trim()) return;
            setBusy(true);
            setError("");
            try {
              await release({
                ip: target.ip,
                until_at: target.until_at,
                reason,
                current_password: current,
              });
              setNotice(`${target.ip} の制限を解除しました。`);
              refresh();
            } catch (e) {
              setError(
                (e as Error).message + " IP 制限を再取得して確認してください。",
              );
              refresh();
            } finally {
              setBusy(false);
            }
          }}
        >
          <Alert
            variant="warning"
            title={`${target.ip} の IP 制限と IP の失敗集計だけを解除します。アカウントの制限・休眠・無効化は維持します。`}
            isInline
          />
          <FormGroup label="解除理由" fieldId="ip-reason" isRequired>
            <TextInput
              id="ip-reason"
              aria-label="解除理由"
              value={reason}
              isRequired
              maxLength={500}
              onChange={(_, v) => setReason(v)}
              isDisabled={busy}
            />
          </FormGroup>
          <FormGroup
            label="管理者の現在のパスワード"
            fieldId="ip-current"
            isRequired
          >
            <TextInput
              id="ip-current"
              aria-label="管理者の現在のパスワード"
              type="password"
              value={current}
              isRequired
              maxLength={128}
              autoComplete="current-password"
              onChange={(_, v) => setCurrent(v)}
              isDisabled={busy}
            />
          </FormGroup>
          <Checkbox
            id="ip-confirm"
            label="対象 IP と影響を確認しました"
            isChecked={checked}
            onChange={(_, v) => setChecked(v)}
            isDisabled={busy}
          />
          <div className="account-toolbar">
            <Button
              type="submit"
              isDisabled={!checked || busy}
              isLoading={busy}
            >
              再認証して IP 制限を解除
            </Button>
            <Button variant="link" isDisabled={busy} onClick={refresh}>
              キャンセル
            </Button>
          </div>
        </Form>
      )}
    </section>
  );
}
