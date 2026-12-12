import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  Title,
} from "@patternfly/react-core";
import { downloadFile } from "./download";

type Request = (path: string, body?: object) => Promise<any>;
const reasons: Record<string, string> = {
  vni_maps_to_multiple_vrfs: "同じ VNI が複数の VRF に関連付けられています。",
  vlan_name_mismatch: "同じ VNI の VLAN 名が機器間で一致しません。",
  nve_membership_missing:
    "必要な NVE membership が確認できない機器があります。",
  operational_state_unavailable:
    "この VNI の稼働状態を取得結果から確認できません。",
};

export function VniCanonicalPanel({
  base,
  path,
  resource,
  page,
  request,
  canReadRaw,
}: {
  base: string;
  path: string;
  resource: number;
  page: number;
  request: Request;
  canReadRaw: boolean;
}) {
  const [open, setOpen] = useState(false),
    [value, setValue] = useState<any>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [selected, setSelected] = useState(""),
    [offset, setOffset] = useState(0);
  const [text, setText] = useState<any>(null),
    [rawError, setRawError] = useState("");
  useEffect(() => {
    if (!open || !canReadRaw) return;
    let active = true;
    setBusy(true);
    setError("");
    setValue(null);
    setSelected("");
    setText(null);
    void request(
      `${path}?vni_resource=${resource}&page=${page}&vni_canonical=true`,
    )
      .then((v) => {
        if (active) setValue(v.canonical);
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
  }, [open, canReadRaw, path, resource, page]);
  const sources = value?.evidence || [];
  const source = selected === "" ? null : sources[Number(selected)];
  useEffect(() => {
    setText(null);
    setRawError("");
    if (!source?.artifact || !canReadRaw) return;
    let active = true;
    void request(
      `${base}/artifacts/${source.artifact.id}?text=true&offset=${offset}`,
    )
      .then((v) => {
        if (active) setText(v);
      })
      .catch((e) => {
        if (active) setRawError(e.message);
      });
    return () => {
      active = false;
    };
  }, [source?.artifact?.id, selected, offset, base, canReadRaw]);
  if (!canReadRaw)
    return (
      <p>
        Canonical 詳細・根拠の原文表示には機密情報の閲覧権限が必要です。CSV
        の詳細は引き続き利用できます。
      </p>
    );
  return (
    <section aria-label="VNI の Canonical 詳細・根拠">
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? "Canonical 詳細・根拠を閉じる" : "Canonical 詳細・根拠を表示"}
      </Button>
      {open && (
        <>
          {busy && (
            <p role="status">
              同じ phase の Canonical 成果物を確認しています。
            </p>
          )}
          {error && <Alert isInline variant="warning" title={error} />}
          {value?.unavailable && (
            <Alert isInline variant="info" title={value.unavailable} />
          )}
          {value?.source && (
            <>
              <details>
                <summary>Canonical 表示ソースデータ</summary>
                <p>{value.source.path}</p>
                <p>SHA-256: {value.source.sha256}</p>
              </details>
              <Button
                variant="link"
                onClick={() =>
                  void downloadFile(
                    request,
                    `${base}/artifacts/${value.source.id}`,
                  ).catch((e) => setError(e.message))
                }
              >
                Canonical YAML をダウンロード
              </Button>
            </>
          )}
          {value?.available && (
            <>
              <p>
                Phase: {value.phase} / 結果 ID: {value.change_id} / 生成日時:{" "}
                {value.generated_at}
              </p>
              <p>
                この VNI の構成整合に関する記録です。Health の PASS／FAIL は
                Checklist
                で確認してください。未記録の理由を推測せず、稼働状態を再判定しません。
              </p>
              {value.truncated && (
                <Alert
                  isInline
                  variant="warning"
                  title="長い値・100 件を超える理由や取得元は省略しています。Canonical YAML の原本で全件を確認できます。"
                />
              )}
              <Title headingLevel="h4">競合理由・未確認事項</Title>
              {!value.conflicts.length && !value.unknowns.length && (
                <p>
                  この resource に紐付く conflicts／unknowns
                  は記録されていません。機器全体の未取得や Health 判定は別です。
                </p>
              )}
              {[
                ["conflicts", "競合"],
                ["unknowns", "未確認"],
              ].map(([key, label]) =>
                value[key].map((finding: any, i: number) => (
                  <details key={`${key}-${i}`}>
                    <summary>
                      {label}：
                      {reasons[finding.reason] ||
                        "記録された reason code を確認してください。"}{" "}
                      ({finding.reason})
                    </summary>
                    <pre className="check-evidence">{finding.details}</pre>
                  </details>
                )),
              )}
              <Title headingLevel="h4">機器別の Canonical 設定・観測値</Title>
              <p>
                現在の CSV ページと同じ機器です。L3VNI の RD・route-target・BGP
                等は記録された値だけを表示します。
              </p>
              {value.devices.map((v: any) => (
                <details key={v.host}>
                  <summary>{v.host} の設定・観測値</summary>
                  <pre className="check-evidence">{v.fields}</pre>
                </details>
              ))}
              <Title headingLevel="h4">取得元の show 結果</Title>
              <p>
                現在の機器ページの取得元です。選択すると保存済み原文を表示します。再収集はしません。
              </p>
              <FormSelect
                aria-label="VNI の根拠 show 結果"
                value={selected}
                onChange={(_, v) => {
                  setSelected(v);
                  setOffset(0);
                }}
              >
                <FormSelectOption
                  value=""
                  label="表示する取得元を選択してください"
                />
                {sources.map((s: any, i: number) => (
                  <FormSelectOption
                    key={i}
                    value={i}
                    label={`${s.host} / ${s.command} / ${s.parse_status || "解析状態未記録"}`}
                  />
                ))}
              </FormSelect>
              {!sources.length && (
                <p>取得元の evidence は記録されていません。</p>
              )}
              {source?.unavailable && (
                <Alert isInline variant="info" title={source.unavailable} />
              )}
              {source?.artifact && (
                <p>
                  表示ソースデータ：{source.artifact.path} /{" "}
                  {source.artifact.category}
                </p>
              )}
              {rawError && (
                <Alert isInline variant="warning" title={rawError} />
              )}
              {source?.artifact && !text && !rawError && (
                <p role="status">保存済み show 結果を読み込んでいます。</p>
              )}
              {text && (
                <>
                  <pre
                    className="check-evidence"
                    aria-label="VNI の根拠 show 原文"
                  >
                    {text.text}
                  </pre>
                  <Button
                    variant="link"
                    isDisabled={offset === 0}
                    onClick={() => setOffset(0)}
                  >
                    show 原文の先頭へ
                  </Button>
                  <Button
                    variant="link"
                    isDisabled={text.next_offset === null}
                    onClick={() => setOffset(text.next_offset)}
                  >
                    show 原文の続きを表示
                  </Button>
                </>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
