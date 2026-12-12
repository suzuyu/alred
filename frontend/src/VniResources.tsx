import React, { useEffect, useId, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

import { VniCanonicalPanel } from "./VniCanonicalPanel";

type Request = (path: string, body?: object) => Promise<any>;
/** Group only verified canonical CSV rows; Status comes from the shared renderer. */
export function VniResources({
  base,
  file,
  request,
  canReadRaw,
}: {
  base: string;
  file: { id: string; path: string };
  request: Request;
  canReadRaw: boolean;
}) {
  const id = useId();
  const [draft, setDraft] = useState(""),
    [query, setQuery] = useState("");
  const [hostDraft, setHostDraft] = useState(""),
    [host, setHost] = useState("");
  const [status, setStatus] = useState(""),
    [page, setPage] = useState(0);
  const [detail, setDetail] = useState<number | null>(null),
    [detailPage, setDetailPage] = useState(0);
  const [list, setList] = useState<any>(null),
    [device, setDevice] = useState<any>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const path = `${base}/artifacts/${file.id}`;
  useEffect(() => {
    let active = true;
    setList(null);
    setDevice(null);
    setError("");
    setBusy(true);
    const params =
      detail === null
        ? `vni_resources=true&page=${page}&query=${encodeURIComponent(query)}&host=${encodeURIComponent(host)}&status=${encodeURIComponent(status)}`
        : `vni_resource=${detail}&page=${detailPage}`;
    void request(`${path}?${params}`)
      .then((v) => {
        if (active) {
          if (detail === null) setList(v);
          else setDevice(v);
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
    };
  }, [path, query, host, status, page, detail, detailPage]);
  return (
    <section aria-label="VNI resource の一覧・詳細">
      <p>
        VNI・VRF ごとの件数と機器数です。Status は構成の整合状態であり、Health
        判定や NVE Up とは別です。詳細は選択した resource の全機器を表示します。
      </p>
      {detail === null && (
        <div className="alred-table-toolbar">
          <FormGroup label="VNI・VRF・機器などを検索" fieldId={`${id}-query`}>
            <TextInput
              id={`${id}-query`}
              value={draft}
              maxLength={200}
              onChange={(_, v) => setDraft(v)}
            />
          </FormGroup>
          <FormGroup label="機器名（完全一致）" fieldId={`${id}-host`}>
            <TextInput
              id={`${id}-host`}
              value={hostDraft}
              maxLength={256}
              onChange={(_, v) => setHostDraft(v)}
            />
          </FormGroup>
          <FormGroup label="構成 Status" fieldId={`${id}-status`}>
            <FormSelect
              id={`${id}-status`}
              value={status}
              onChange={(_, v) => {
                setStatus(v);
                setPage(0);
              }}
            >
              <FormSelectOption value="" label="すべて" />
              {["CONSISTENT", "DEVICE_VARIANT", "CONFLICT", "UNKNOWN"].map(
                (v) => (
                  <FormSelectOption key={v} value={v} label={v} />
                ),
              )}
            </FormSelect>
          </FormGroup>
          <Button
            isDisabled={busy}
            onClick={() => {
              setQuery(draft);
              setHost(hostDraft);
              setPage(0);
            }}
          >
            検索条件を適用
          </Button>
          <Button
            variant="link"
            onClick={() => {
              setDraft("");
              setQuery("");
              setHostDraft("");
              setHost("");
              setStatus("");
              setPage(0);
            }}
          >
            検索条件を解除
          </Button>
        </div>
      )}
      {detail !== null && (
        <Button
          variant="link"
          onClick={() => {
            setDetail(null);
            setDetailPage(0);
          }}
        >
          VNI 一覧に戻る
        </Button>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">VNI resource を読み込んでいます。</p>}
      {list && (
        <>
          <p>
            表示対象 {list.matched} resource / 全 {list.total} resource。100
            件ずつ表示します。ダウンロードは絞り込み前の CSV 全件です。
          </p>
          <p>
            全体の構成 Status：
            {["CONSISTENT", "DEVICE_VARIANT", "CONFLICT", "UNKNOWN"]
              .map((v) => `${v} ${list.summary[v] || 0} 件`)
              .join(" / ")}
          </p>
          <div
            className="account-table-scroll"
            tabIndex={0}
            aria-label="VNI resource 表の横スクロール"
          >
            <table className="account-table" aria-label="VNI resource 一覧">
              <thead>
                <tr>
                  {["種別", "VNI", "VRF", "機器数", "構成 Status", "操作"].map(
                    (v) => (
                      <th key={v} scope="col">
                        {v}
                      </th>
                    ),
                  )}
                </tr>
              </thead>
              <tbody>
                {list.resources.map((v: any) => (
                  <tr key={v.index}>
                    <td>{v.resource_type}</td>
                    <td>{v.vni}</td>
                    <td>{v.vrf}</td>
                    <td>{v.device_count}</td>
                    <td>{v.status}</td>
                    <td>
                      <Button
                        variant="link"
                        aria-label={`${v.resource_type} ${v.vni} ${v.vrf} の機器別詳細`}
                        onClick={() => {
                          setDetail(v.index);
                          setDetailPage(0);
                        }}
                      >
                        機器別詳細
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!list.resources.length && (
            <p>
              {list.total
                ? "条件に一致する VNI resource はありません。"
                : "生成済みですが、表示する行がありません。"}
            </p>
          )}
          <Button
            variant="secondary"
            isDisabled={busy || page === 0}
            onClick={() => setPage((v) => v - 1)}
          >
            前の resource ページ
          </Button>
          <Button
            variant="secondary"
            isDisabled={busy || !list.has_next}
            onClick={() => setPage((v) => v + 1)}
          >
            次の resource ページ
          </Button>
        </>
      )}
      {device && (
        <>
          <Title headingLevel="h3">
            {device.resource.resource_type} {device.resource.vni} /{" "}
            {device.resource.vrf} の機器別詳細
          </Title>
          <p>
            構成 Status：{device.resource.status} /{" "}
            {device.resource.device_count} 台 / CSV {device.table.total}{" "}
            行。検索条件で他の機器行を除外しません。
          </p>
          <p>
            CSV に収録された値です。競合理由や CSV にない設定・取得元は、 同じ
            phase の Canonical 詳細・根拠で確認できます。Health の合否は
            同じ収集結果の Checklist で確認してください。
          </p>
          {device.table.cells_truncated && (
            <Alert
              isInline
              variant="warning"
              title="長いセルは表示を省略しています。CSV のダウンロードで全文を確認できます。"
            />
          )}
          <div
            className="account-table-scroll"
            tabIndex={0}
            aria-label="VNI の機器別詳細表の横スクロール"
          >
            <table className="account-table" aria-label="VNI の機器別詳細">
              <thead>
                <tr>
                  {device.table.columns.map((v: string, i: number) => (
                    <th key={i} scope="col">
                      {v}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {device.table.rows.map((row: string[], i: number) => (
                  <tr key={i}>
                    {row.map((v, n) => (
                      <td key={n}>{v}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <VniCanonicalPanel
            key={`${path}-${detail}-${detailPage}`}
            base={base}
            path={path}
            resource={detail!}
            page={detailPage}
            request={request}
            canReadRaw={canReadRaw}
          />
          <Button
            variant="secondary"
            isDisabled={busy || detailPage === 0}
            onClick={() => setDetailPage((v) => v - 1)}
          >
            前の機器ページ
          </Button>
          <Button
            variant="secondary"
            isDisabled={busy || !device.table.has_next}
            onClick={() => setDetailPage((v) => v + 1)}
          >
            次の機器ページ
          </Button>
        </>
      )}
    </section>
  );
}
