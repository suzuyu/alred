import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
export function SavedRoutePicker({
  project,
  scope,
  value,
  onChange,
  request,
  disabled,
  label,
}: {
  project: string;
  scope: string;
  value: string;
  onChange: (value: string) => void;
  request: (path: string) => Promise<any>;
  disabled: boolean;
  label: string;
}) {
  const [items, setItems] = useState<any[]>([]),
    [error, setError] = useState("");
  const [cursor, setCursor] = useState<number | null>(null),
    [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(false);
  const base = `projects/${encodeURIComponent(project)}/saved-results?scope_id=${encodeURIComponent(scope || project)}&state=succeeded`;
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setItems([]);
    setCursor(null);
    request(base)
      .then((result) => {
        if (active) {
          setItems(result.items);
          setCursor(result.next_before);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [project, scope, refresh]);
  return (
    <div>
      <p>
        公開済みの正常性確認から成功した経路コマンドを読み取ります。必要な経路が含まれるかは入力確認で検証します。機器へは接続しません。保存済み入力の解析は片側
        64 MiB・200 コマンドまでです。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <FormSelect
        aria-label={`${label} の収集結果`}
        value={value}
        isDisabled={disabled || loading}
        onChange={(_, v) => onChange(v)}
      >
        <FormSelectOption
          value=""
          label={loading ? "候補を読み込み中…" : "収集結果を選択してください"}
        />
        {items.map((item) => (
          <FormSelectOption
            key={item.id}
            value={item.id}
            label={`${item.completed_at} / ${item.purpose} / ${item.target_count} 台 / ${item.id.slice(0, 12)}`}
          />
        ))}
      </FormSelect>
      <Button
        variant="link"
        isDisabled={disabled || loading}
        onClick={() => {
          onChange("");
          setRefresh((n) => n + 1);
        }}
      >
        候補を更新
      </Button>
      {cursor && (
        <Button
          variant="link"
          isDisabled={disabled || loading}
          onClick={async () => {
            setLoading(true);
            try {
              const result = await request(base + `&before=${cursor}`);
              setItems((old) => [...old, ...result.items]);
              setCursor(result.next_before);
            } catch (e: any) {
              setError(e.message);
            } finally {
              setLoading(false);
            }
          }}
        >
          候補をさらに表示
        </Button>
      )}
    </div>
  );
}
