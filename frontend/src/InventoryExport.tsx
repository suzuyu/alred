import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Title,
} from "@patternfly/react-core";

type Device = {
  hostname: string;
  ip: string;
  role: string;
  site: string;
  infrastructure: string;
  fabric_ids: string[];
};
type Preview = {
  filename: string;
  size: number;
  sha256: string;
  confirmation: string;
  drift_warning: boolean;
  cli?: string;
  source?: string;
  manifest: {
    inventory_revision: string;
    devices: Device[];
    files: { name: string; size: number; sha256: string }[];
    tf_excluded: { hostname: string; reason: string }[];
  };
};
type Props = {
  projectId: string;
  scopeId: string;
  busy: boolean;
  request: (path: string, body?: object) => Promise<any>;
};
export function InventoryExport({ projectId, scopeId, busy, request }: Props) {
  const [format, setFormat] = useState("zip");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [cli, setCli] = useState(false);
  const [source, setSource] = useState(false);
  const [page, setPage] = useState(0);
  const generation = useRef(0);
  const requestKey = useRef(crypto.randomUUID());
  useEffect(() => {
    generation.current += 1;
    setPreview(null);
    requestKey.current = crypto.randomUUID();
    setError("");
    setNotice("");
    setPage(0);
    setCli(false);
    setSource(false);
    return () => {
      generation.current += 1;
    };
  }, [projectId, scopeId, format]);
  const endpoint = `projects/${encodeURIComponent(projectId)}/inventory-export`;
  const create = async () => {
    const ticket = generation.current;
    requestKey.current = crypto.randomUUID();
    setPreview(null);
    setNotice("");
    setError("");
    setPage(0);
    try {
      const result = await request(
        endpoint +
          "?" +
          new URLSearchParams({
            format,
            ...(scopeId ? { scope_id: scopeId } : {}),
          }),
      );
      if (ticket === generation.current) setPreview(result);
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    }
  };
  const enqueue = async () => {
    if (!preview) return;
    const ticket = generation.current;
    setError("");
    setNotice("");
    try {
      const result = await request(
        `projects/${encodeURIComponent(projectId)}/inventory-export-jobs`,
        {
          format: "zip",
          scope_id: scopeId || null,
          confirmation: preview.confirmation,
          request_key: requestKey.current,
        },
      );
      if (ticket === generation.current)
        setNotice(
          `Job ${result.id} を受け付けました。実行履歴で状態確認・取消・成果物取得ができます。`,
        );
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    }
  };
  const download = async () => {
    if (!preview) return;
    const ticket = generation.current;
    setError("");
    setNotice("");
    try {
      const reply = await request(endpoint, {
        format,
        scope_id: scopeId || null,
        confirmation: preview.confirmation,
      });
      if (ticket !== generation.current) return;
      const bytes = Uint8Array.from(atob(reply.content_base64), (c) =>
        c.charCodeAt(0),
      );
      const url = URL.createObjectURL(
        new Blob([bytes], {
          type:
            format === "zip" ? "application/zip" : "text/plain;charset=utf-8",
        }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = reply.filename;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice(`${reply.filename} のダウンロードを開始しました。`);
    } catch (e) {
      if (ticket === generation.current) {
        setError((e as Error).message);
        setPreview(null);
      }
    }
  };
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">ダウンロード</Title>
        <Title headingLevel="h2">機器台帳（hosts）</Title>
        <p>
          ヘッダーで選択した
          Project・基盤・機器範囲の公開済み台帳を取得します。対象は閲覧権限のある機器です。
        </p>
        <p>
          認証情報と任意の追加属性は含みません。Terraform は NX-OS
          のみを対象とし、認証情報は実行側で変数へ指定します。
        </p>
        {!projectId && (
          <Alert
            isInline
            variant="info"
            title="ヘッダーで Project を選択してください。"
          />
        )}
        {error && <Alert isInline variant="danger" title={error} />}
        {notice && <Alert isInline variant="success" title={notice} />}
        <FormGroup label="取得形式" fieldId="inventory-export-format">
          <FormSelect
            id="inventory-export-format"
            value={format}
            isDisabled={busy}
            onChange={(_, value) => {
              setPreview(null);
              setFormat(value);
            }}
          >
            <FormSelectOption
              value="zip"
              label="ZIP（TXT・YAML・Terraform・Manifest）"
            />
            <FormSelectOption value="txt" label="hosts.txt" />
            <FormSelectOption value="yaml" label="hosts.yaml" />
            <FormSelectOption value="tf" label="hosts.tf（Terraform）" />
          </FormSelect>
        </FormGroup>
        <Button isDisabled={!projectId || busy} onClick={create}>
          取得内容を作成
        </Button>
        {preview && (
          <>
            <p>
              対象 {preview.manifest.devices.length} 台 / 公開版:{" "}
              {preview.manifest.inventory_revision}
            </p>
            <p>
              {preview.filename} / {preview.size.toLocaleString()} bytes
            </p>
            {preview.drift_warning && (
              <Alert
                isInline
                variant="warning"
                title="参照コピーの手編集を検出しています。今回の取得は公開済みの不変台帳を使用します。"
              />
            )}
            <div
              className="account-table-scroll"
              tabIndex={0}
              aria-label="台帳取得対象の横スクロール"
            >
              <table
                className="account-table"
                style={{ minWidth: "44rem" }}
                aria-label="台帳取得対象"
              >
                <thead>
                  <tr>
                    <th>Hostname</th>
                    <th>管理 IP</th>
                    <th>Role</th>
                    <th>Site</th>
                    <th>基盤</th>
                    <th>Fabric</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.manifest.devices
                    .slice(page * 50, (page + 1) * 50)
                    .map((d) => (
                      <tr key={d.hostname}>
                        <th scope="row">{d.hostname}</th>
                        <td>{d.ip}</td>
                        <td>{d.role}</td>
                        <td>{d.site || "未分類"}</td>
                        <td>{d.infrastructure || "未分類"}</td>
                        <td>{d.fabric_ids.join(", ") || "未所属"}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <Button
              variant="secondary"
              isDisabled={page === 0}
              onClick={() => setPage((p) => p - 1)}
            >
              前の 50 件
            </Button>
            <span>
              {" "}
              {page * 50 + 1}〜
              {Math.min((page + 1) * 50, preview.manifest.devices.length)}{" "}
              件{" "}
            </span>
            <Button
              variant="secondary"
              isDisabled={(page + 1) * 50 >= preview.manifest.devices.length}
              onClick={() => setPage((p) => p + 1)}
            >
              次の 50 件
            </Button>
            {preview.manifest.tf_excluded.length > 0 && (
              <Alert
                isInline
                variant="warning"
                title={`Terraform 対象外: ${preview.manifest.tf_excluded.length} 台`}
              >
                <ul>
                  {preview.manifest.tf_excluded.map((d) => (
                    <li key={d.hostname}>
                      {d.hostname}: {d.reason}
                    </li>
                  ))}
                </ul>
              </Alert>
            )}
            <details>
              <summary>生成ファイル・SHA-256</summary>
              <ul>
                {preview.manifest.files.map((f) => (
                  <li key={f.name} style={{ overflowWrap: "anywhere" }}>
                    {f.name} / {f.size} bytes / {f.sha256}
                  </li>
                ))}
              </ul>
            </details>
            {format === "zip" && (
              <Button variant="secondary" isDisabled={busy} onClick={enqueue}>
                ZIP 生成を job として実行
              </Button>
            )}
            <Button isDisabled={busy} onClick={download}>
              {preview.filename} をダウンロード
            </Button>
            {preview.cli && (
              <div>
                <Button variant="link" onClick={() => setCli(!cli)}>
                  同等の CLI
                </Button>
                {cli && (
                  <>
                    <p>
                      出力先が既に存在する場合は別のファイル名を指定してください。
                    </p>
                    <pre
                      style={{
                        whiteSpace: "pre-wrap",
                        overflowWrap: "anywhere",
                      }}
                    >
                      {preview.cli}
                    </pre>
                  </>
                )}
              </div>
            )}
            {preview.source && (
              <div>
                <Button variant="link" onClick={() => setSource(!source)}>
                  表示ソースデータ
                </Button>
                {source && (
                  <p style={{ overflowWrap: "anywhere" }}>
                    {preview.source}（Project 配下の公開済み不変台帳）
                  </p>
                )}
              </div>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
