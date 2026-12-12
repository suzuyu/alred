import React, { useState } from "react";
import { Alert, Button, TextArea } from "@patternfly/react-core";
import { yaml } from "./yamlText";

type Request = (path: string, body?: object) => Promise<any>;
export function AllocationYaml({
  value,
  label,
  project,
  scope,
  fabric,
  kind,
  request,
  disabled,
  onChange,
  onDirty,
}: {
  value: any;
  label: string;
  project: string;
  scope: string;
  fabric: string;
  kind: "vlan-policy" | "allocation-pools" | "vrf-pool";
  request: Request;
  disabled?: boolean;
  onChange: (v: any) => void;
  onDirty: (v: boolean) => void;
}) {
  const serialized = yaml(value);
  const [text, setText] = useState(serialized),
    [dirty, setDirty] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  function changeDirty(v: boolean) {
    setDirty(v);
    onDirty(v);
  }
  async function apply() {
    setBusy(true);
    setError("");
    try {
      const result = await request(
        `projects/${project}/allocations/edit-document`,
        {
          scope_id: scope,
          fabric_id: fabric,
          kind,
          yaml_text: text,
        },
      );
      onChange(result.document);
      changeDirty(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <details>
      <summary>{label}（YAML 表示・直接編集）</summary>
      <p>
        フォームの内容を表示しています。直接編集後は検証してフォームへ反映してください。この操作では保存しません。コメントと書式は再表示時に整形されます。
      </p>
      {dirty && (
        <Alert
          isInline
          variant="info"
          title="未反映の YAML があります。反映または編集の破棄を行ってから、フォーム編集・保存を続けてください。"
        />
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      <TextArea
        aria-label={`${label} YAML`}
        value={dirty ? text : serialized}
        rows={18}
        isDisabled={disabled || busy}
        onChange={(_, v) => {
          setText(v);
          changeDirty(true);
          setError("");
        }}
      />
      <Button
        variant="secondary"
        isDisabled={disabled || busy || !dirty}
        onClick={() => void apply()}
      >
        検証してフォームへ反映
      </Button>{" "}
      <Button
        variant="link"
        isDisabled={disabled || busy || !dirty}
        onClick={() => {
          setText(serialized);
          changeDirty(false);
          setError("");
        }}
      >
        YAML の編集を破棄
      </Button>{" "}
      <Button
        variant="link"
        onClick={() => {
          const url = URL.createObjectURL(
            new Blob([dirty ? text : serialized], {
              type: "text/yaml;charset=utf-8",
            }),
          );
          const a = document.createElement("a");
          a.href = url;
          a.download = `${kind}.yaml`;
          a.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        }}
      >
        YAML をダウンロード
      </Button>
    </details>
  );
}
