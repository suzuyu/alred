import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";

export function CheckEvidence({
  base,
  artifact,
  index,
  metadata,
  request,
  canReadRaw,
  label = "根拠",
}: {
  base: string;
  artifact: string;
  index: number;
  metadata: string;
  canReadRaw: boolean;
  label?: string;
  request: (path: string) => Promise<any>;
}) {
  const [open, setOpen] = useState(false);
  const [sources, setSources] = useState<any[] | null>(null);
  const [selected, setSelected] = useState(0);
  const [truncated, setTruncated] = useState(false);
  const [offset, setOffset] = useState(0);
  const [text, setText] = useState<any>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open || !canReadRaw) return;
    let active = true;
    setSources(null);
    setTruncated(false);
    setError("");
    setText(null);
    setSelected(0);
    setOffset(0);
    void request(`${base}/artifacts/${artifact}?evidence_check=${index}`)
      .then((v) => {
        if (active) {
          setSources(v.sources);
          setTruncated(Boolean(v.truncated));
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [open, base, artifact, index, canReadRaw]);
  const source = sources?.[selected];
  useEffect(() => {
    setText(null);
    if (!open || !canReadRaw || !source?.artifact) return;
    let active = true;
    setError("");
    void request(
      `${base}/artifacts/${artifact}?evidence_check=${index}&evidence_source=${selected}&offset=${offset}`,
    )
      .then((v) => {
        if (active) setText(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [
    open,
    source?.artifact?.id,
    selected,
    offset,
    base,
    artifact,
    index,
    canReadRaw,
  ]);
  if (!canReadRaw)
    return (
      <details>
        <summary>{label}</summary>
        <p>show 結果の原文表示には機密情報の閲覧権限が必要です。</p>
        <details>
          <summary>取得元・解析の詳細</summary>
          <pre className="check-evidence">{metadata}</pre>
        </details>
      </details>
    );
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{label}</summary>
      {open && (
        <div aria-label="判定に使用した show 結果">
          {error && (
            <Alert isInline variant="warning" title={error}>
              show
              結果の原文表示には機密情報の閲覧権限が必要です。権限と保存状態を確認してください。
            </Alert>
          )}
          {sources === null && !error && <p>判定元を確認中…</p>}
          {truncated && (
            <p>
              根拠は先頭 64 件を表示しています。全件は結果 JSON
              で確認してください。
            </p>
          )}
          {sources?.length === 0 && (
            <p>判定に使った show 結果が記録されていません。</p>
          )}
          {!!sources?.length && (
            <>
              <FormSelect
                aria-label="根拠の show コマンド"
                value={selected}
                onChange={(_, v) => {
                  setSelected(Number(v));
                  setOffset(0);
                }}
              >
                {sources.map((s, i) => (
                  <FormSelectOption key={i} value={i} label={s.command} />
                ))}
              </FormSelect>
              {source?.unavailable && <p>{source.unavailable}</p>}
              {source?.artifact && !text && !error && (
                <p>show 結果を読み込み中…</p>
              )}
              {text && (
                <>
                  <pre className="check-evidence">{text.text}</pre>
                  <Button
                    variant="link"
                    isDisabled={offset === 0}
                    onClick={() => setOffset(0)}
                  >
                    先頭へ
                  </Button>
                  <Button
                    variant="link"
                    isDisabled={text.next_offset === null}
                    onClick={() => setOffset(text.next_offset)}
                  >
                    続きを表示
                  </Button>
                  <p>この判定時の保存済み出力です。再収集は行いません。</p>
                </>
              )}
            </>
          )}
          <details>
            <summary>取得元・解析の詳細</summary>
            <pre className="check-evidence">{metadata}</pre>
          </details>
        </div>
      )}
    </details>
  );
}
