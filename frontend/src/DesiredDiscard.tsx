import React, { useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextInput,
} from "@patternfly/react-core";

export function DesiredDiscard({
  endpoint,
  scope,
  request,
  onDone,
}: {
  endpoint: string;
  scope: string | null;
  request: (path: string, body?: object) => Promise<any>;
  onDone: () => Promise<void>;
}) {
  const [review, setReview] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <Button
        variant="link"
        isDisabled={busy}
        onClick={() =>
          run(async () => {
            setConfirmed(false);
            setReview(
              await request(
                `${endpoint}/discard-review?${new URLSearchParams(scope ? { scope_id: scope } : {})}`,
              ),
            );
          })
        }
      >
        候補を破棄
      </Button>
      {review && (
        <section aria-label="未採用候補の破棄確認">
          <h3>未採用候補の破棄確認</h3>
          <p>
            候補の履歴と YAML は保持します。希望状態・機器 Config・補助 static
            route の登録情報は変更しません。割当予約は自動解放しません。
          </p>
          {review.discarded ? (
            <Alert isInline variant="info" title="この候補は破棄済みです。" />
          ) : (
            <>
              {review.blockers.map((s: string) => (
                <Alert key={s} isInline variant="warning" title={s} />
              ))}
              {review.reservations.map((r: any) => (
                <p key={r.id}>
                  割当予約：{r.id} ／ {r.state}
                </p>
              ))}
              {review.operations.map((w: any) => (
                <p key={w.operation} style={{ overflowWrap: "anywhere" }}>
                  関連作業：{w.operation} ／ {w.state}
                </p>
              ))}
              {review.can_discard && (
                <>
                  <FormGroup
                    label="候補の破棄理由"
                    isRequired
                    fieldId={`discard-reason-${endpoint.split("/").pop()}`}
                  >
                    <TextInput
                      id={`discard-reason-${endpoint.split("/").pop()}`}
                      aria-label="候補の破棄理由（必須）"
                      placeholder="例：別の候補で計画を進めるため"
                      value={reason}
                      maxLength={1000}
                      onChange={(_, v) => setReason(v)}
                      isDisabled={busy}
                    />
                  </FormGroup>
                  <Checkbox
                    id={`discard-${endpoint.split("/").pop()}`}
                    label="この未採用候補を破棄することを確認しました"
                    isChecked={confirmed}
                    onChange={(_, v) => setConfirmed(v)}
                    isDisabled={busy}
                  />
                  <Button
                    variant="danger"
                    isDisabled={busy || !confirmed || !reason.trim()}
                    onClick={() =>
                      run(async () => {
                        const result = await request(`${endpoint}/discard`, {
                          scope_id: scope,
                          candidate_hash: review.candidate_hash,
                          reason,
                          confirmed: true,
                        });
                        setReview(result);
                        await onDone();
                      })
                    }
                  >
                    確認した候補を破棄
                  </Button>
                </>
              )}
            </>
          )}
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => {
              setReview(null);
              setError("");
            }}
          >
            閉じる
          </Button>
        </section>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
    </div>
  );
}
