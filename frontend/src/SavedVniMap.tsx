import React, { useEffect, useState, useRef } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import { HealthVniResult } from "./HealthResult";

type Request = (path: string, body?: object) => Promise<any>;
/** Shared saved-results APIs enforce Project, selected scope, hash and retention. */
export function SavedVniMap({
  project,
  scope,
  request,
  onOverlayReference,
}: {
  project: string;
  scope: string;
  request: Request;
  onOverlayReference?: (reference: { id: string; phase: string }) => void;
}) {
  const [items, setItems] = useState<any[]>([]),
    [selected, setSelected] = useState("");
  const [next, setNext] = useState<number | null>(null),
    [value, setValue] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [refresh, setRefresh] = useState(0);
  const epoch = useRef(0);
  const base = `projects/${encodeURIComponent(project)}/saved-results`;
  const scopeQuery = `scope_id=${encodeURIComponent(scope || project)}`;
  useEffect(() => {
    const ticket = ++epoch.current;
    let active = true;
    setItems([]);
    setSelected("");
    setValue(null);
    setError("");
    setNext(null);
    if (!project) return;
    setBusy(true);
    void request(`${base}?${scopeQuery}&state=succeeded&profile=nxos-overlay`)
      .then((v) => {
        if (active) {
          setItems(v.items);
          setNext(v.next_before);
          setSelected(v.items.find((i: any) => i.available)?.id || "");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
      if (epoch.current === ticket) epoch.current++;
    };
  }, [project, scope, refresh]);
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    if (!selected) return;
    setBusy(true);
    void request(`${base}/${selected}/artifacts?${scopeQuery}`)
      .then((v) => {
        if (active) setValue({ ...v, resource_base: `${base}/${selected}` });
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [selected, project, scope, refresh]);
  const source = items.find((i) => i.id === selected);
  return (
    <section aria-label="保存済み正常性確認の VNI-MAP">
      <p>
        nxos-overlay
        の保存済み収集結果を選択します。構成資料の生成世代とは別の参照です。機器別最新
        Config から稼働状態を推測せず、選択した結果の VNI-MAP だけを表示します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">VNI-MAP を読み込んでいます。</p>}
      <FormGroup label="VNI-MAP の収集結果" fieldId="saved-vni-source">
        <FormSelect
          id="saved-vni-source"
          value={selected}
          onChange={(_, v) => setSelected(v)}
        >
          <FormSelectOption value="" label="収集結果を選択" />
          {items.map((i) => (
            <FormSelectOption
              key={i.id}
              value={i.id}
              label={`${i.change_id || i.id} / ${i.phase || i.purpose || ""} / ${i.created_at} → ${i.completed_at}`}
              isDisabled={!i.available}
            />
          ))}
        </FormSelect>
      </FormGroup>
      <Button
        variant="link"
        isDisabled={busy}
        onClick={() => setRefresh((v) => v + 1)}
      >
        収集結果の候補を更新
      </Button>
      {next !== null && (
        <Button
          variant="link"
          isDisabled={busy}
          onClick={async () => {
            const ticket = epoch.current;
            setBusy(true);
            setError("");
            try {
              const v = await request(
                `${base}?${scopeQuery}&state=succeeded&profile=nxos-overlay&before=${next}`,
              );
              if (ticket !== epoch.current) return;
              setItems((old) => [...old, ...v.items]);
              setNext(v.next_before);
            } catch (e) {
              if (ticket !== epoch.current) return;
              setValue(null);
              setItems([]);
              setSelected("");
              setError((e as Error).message);
            } finally {
              if (ticket === epoch.current) setBusy(false);
            }
          }}
        >
          以前の収集結果を表示
        </Button>
      )}
      {!items.length && !busy && !error && (
        <p>
          この範囲の nxos-overlay
          収集結果はありません。収集・正常性確認で作成するか、CLI
          の結果を収集結果ページで取り込んでください。
        </p>
      )}
      {source && (
        <p>
          固定参照：{source.id} / {source.phase || source.purpose} / 開始{" "}
          {source.created_at} / 完了 {source.completed_at}。CONSISTENT と正常性
          PASS・NVE Up は別の状態です。
        </p>
      )}
      {value &&
        source &&
        onOverlayReference &&
        value.can_read_raw !== false &&
        ["before", "inspection", "after", "rollback"].includes(source.purpose) && (
          <section aria-label="VNI-MAP から設定の検討">
            <p>
              選択した結果を Overlay
              変更計画へ引き継ぎます。設定対象と追加するセグメントは計画画面で指定します。機器操作は自動実行しません。
            </p>
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() =>
                onOverlayReference({ id: source.id, phase: source.purpose })
              }
            >
              Overlay 変更計画で設定を検討
            </Button>
          </section>
        )}
      {value && (
        <HealthVniResult
          key={selected}
          ident={selected}
          value={value}
          request={(path, body) =>
            request(
              path + (path.includes("?") ? "&" : "?") + scopeQuery,
              body,
            ).catch((e) => {
              if ([401, 403, 404].includes(e.status)) {
                setValue(null);
                setItems([]);
                setSelected("");
                setError(e.message);
              }
              throw e;
            })
          }
        />
      )}
    </section>
  );
}
