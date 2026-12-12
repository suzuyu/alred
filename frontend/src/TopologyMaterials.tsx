import React, { useState, useEffect } from "react";
import { Alert, Button } from "@patternfly/react-core";
import { downloadFile } from "./download";

type Request = (path: string, body?: object) => Promise<any>;
export function TopologyMaterials({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const materials = value.data.materials;
  if (!materials)
    return (
      <p>
        この世代の構成資料は未生成です。「入力・生成」で生成してください。閲覧時には生成しません。
      </p>
    );
  const nodes = Object.entries(materials.nodes || {}) as [string, any][];
  const links = materials.links || [];
  return (
    <section aria-label="構成資料の詳細">
      <h2>構成資料：Mermaid Markdown ＋ Containerlab YAML</h2>
      <p>
        明示 node 定義 {nodes.length} / 採用接続 {links.length}。条件：
        {materials.options.direction} / confidence{" "}
        {materials.options.min_confidence}。
      </p>
      <p>
        生成した YAML の内容です。kind・image の動作検証、Lab
        起動、設定投入は実施していません。原構成の管理 IP
        を含む場合があるため、Lab で利用する場合は Containerlab の Lab Project
        生成で変換してください。
      </p>
      {!links.length && (
        <Alert
          isInline
          variant="info"
          title="採用接続が 0 件です。入力の未取得・confidence 条件・物理 endpoint の制限を確認してください。実際の未接続を意味しません。"
        />
      )}
      {!nodes.length ? (
        <p>
          node 定義なし。接続 endpoint
          のホスト名とは区別してください。kind・image・startup-config
          は未指定です。
        </p>
      ) : (
        <div
          className="alred-table-scroll"
          role="region"
          aria-label="資料の node 一覧"
          tabIndex={0}
        >
          <table className="alred-data-table">
            <thead>
              <tr>
                {["node", "kind", "image", "startup-config"].map((c) => (
                  <th key={c} scope="col">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {nodes.map(([name, n]) => (
                <tr key={name}>
                  <td>{name}</td>
                  <td>{n.kind || "未指定"}</td>
                  <td>
                    {n.image || materials.kinds?.[n.kind]?.image || "未指定"}
                  </td>
                  <td>{n["startup-config"] || "未指定"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3>収録接続</h3>
      <div
        className="alred-table-scroll"
        role="region"
        aria-label="資料の接続一覧"
        tabIndex={0}
      >
        <table className="alred-data-table">
          <thead>
            <tr>
              <th scope="col">endpoint A</th>
              <th scope="col">endpoint B</th>
            </tr>
          </thead>
          <tbody>
            {links.map((l: any, i: number) => (
              <tr key={i}>
                <td>{l.endpoints[0]}</td>
                <td>{l.endpoints[1]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {materials.files.map((f: any) => (
        <MaterialRaw
          key={f.path}
          ident={ident}
          file={value.files.find((v: any) => v.path === f.path)}
          request={request}
        />
      ))}
    </section>
  );
}
function MaterialRaw({
  ident,
  file,
  request,
}: {
  ident: string;
  file: any;
  request: Request;
}) {
  const [text, setText] = useState<any>(null),
    [offset, setOffset] = useState(0),
    [error, setError] = useState("");
  const [open, setOpen] = useState(false),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    setText(null);
    setError("");
    if (!open || !file) return;
    setBusy(true);
    void request(
      `jobs/${ident}/artifacts/${file.id}?text=true&offset=${offset}`,
    )
      .then((v) => {
        if (active) setText(v);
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
  }, [ident, file?.id, offset, open]);
  if (!file) return <p>必須成果物が見つかりません。</p>;
  return (
    <section>
      <p>
        {file.path}{" "}
        <Button variant="link" onClick={() => setOpen((v) => !v)}>
          原文を表示
        </Button>{" "}
        <Button
          variant="link"
          onClick={() =>
            void downloadFile(
              request,
              `jobs/${ident}/artifacts/${file.id}`,
            ).catch((e) => setError(e.message))
          }
        >
          ダウンロード
        </Button>
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {open && (
        <>
          <p>表示ソースデータ：{file.path}</p>
          {busy && <p role="status">原文を読み込んでいます。</p>}
          {text && (
            <>
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {text.text}
              </pre>
              <Button
                isDisabled={busy || offset === 0}
                onClick={() => setOffset(0)}
              >
                先頭
              </Button>
              <Button
                isDisabled={busy || text.next_offset == null}
                onClick={() => setOffset(text.next_offset)}
              >
                続きを表示
              </Button>
            </>
          )}
        </>
      )}
    </section>
  );
}
