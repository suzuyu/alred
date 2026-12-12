import React, { useEffect, useState } from "react";
import { Alert, Button, Checkbox } from "@patternfly/react-core";

export function OverlayTargetGroups({
  project,
  scope,
  source,
  hosts,
  request,
  selection,
  change,
  apply,
}: {
  project: string;
  scope: string;
  source: string;
  hosts: string[];
  request: (path: string, body?: object) => Promise<any>;
  selection: any[];
  change: (groups: any[]) => void;
  apply: (hosts: string[]) => void;
}) {
  const [items, setItems] = useState<any[]>([]),
    [error, setError] = useState("");
  const [warnings, setWarnings] = useState<string[]>([]),
    [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    setItems([]);
    setError("");
    setWarnings([]);
    if (project && scope)
      void request(
        `projects/${project}/device-groups?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) {
            setItems(v.items);
            setWarnings(v.warnings);
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [project, scope, source, refresh]);
  const chosen = items.filter((g) =>
    selection.some((s) => s.id === g.id && s.revision === g.revision),
  );
  const union = Array.from(
    new Set<string>(chosen.flatMap((g) => g.hosts)),
  ).sort();
  return (
    <section aria-label="設定対象のデバイスグループ">
      <h3>デバイスグループから選択</h3>
      <p>
        複数グループを反映した後、下の機器一覧で個別調整できます。正常性確認の観測対象は変更しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {warnings.map((w) => (
        <Alert key={w} isInline variant="warning" title={w} />
      ))}
      {!items.length && <p>選択可能なデバイスグループはありません。</p>}
      {items.map((g) => {
        const missing = g.hosts.filter((h: string) => !hosts.includes(h));
        return (
          <div key={g.id}>
            <Checkbox
              id={`overlay-group-${g.id}`}
              label={`${g.name}（${g.hosts.length} 台） / ${g.source}`}
              isChecked={chosen.some((s) => s.id === g.id)}
              isDisabled={!!missing.length}
              onChange={(_, v) =>
                change(v ? [...chosen, g] : chosen.filter((s) => s.id !== g.id))
              }
            />
            {missing.length > 0 && (
              <p>
                参照データにない機器：{missing.join(", ")}
                。全機器を含む参照データを選択してください。
              </p>
            )}
            <details>
              <summary>グループの機器・定義の版</summary>
              <p>{g.hosts.join(", ")}</p>
              <code style={{ overflowWrap: "anywhere" }}>{g.revision}</code>
            </details>
          </div>
        );
      })}
      <Button
        isDisabled={!union.length || union.some((h) => !hosts.includes(h))}
        onClick={() => apply(union)}
      >
        グループの機器を対象に反映
      </Button>{" "}
      <Button
        variant="link"
        onClick={() => {
          change([]);
          setRefresh((v) => v + 1);
        }}
      >
        グループ候補を再取得
      </Button>
      <p>再取得はグループ選択だけを解除し、個別の対象機器を維持します。</p>
    </section>
  );
}
