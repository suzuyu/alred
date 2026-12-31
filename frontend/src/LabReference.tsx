import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import { LabSetup, useLabNavigation } from "./LabNavigation";
import { EvidenceImport } from "./EvidenceImport";
import { CliCode } from "./OfflineAnalysis";
import { PackageCopy } from "./VirtualLabs";

type Source = {
  id: string;
  name: string;
  can_import: boolean;
  can_export: boolean;
};
type Material = {
  id: string;
  archive_sha256: string | null;
  hosts: string[];
  received_at: string;
  created_at: string;
  acquisitions?: Record<string, string | null>;
  provenance: {
    kind: string;
    mode?: string;
    link_details?: LinkDetail[];
    included?: string[];
    observations?: {
      host: string;
      command: string;
      acquired_at: string | null;
    }[];
    rows?: RecordRow[];
  };
};
export function LabReference() {
  const { request, project } = useLabNavigation();
  const [sources, list] = useState<Source[]>([]),
    [selected, choose] = useState(project),
    [setup, prepare] = useState(false),
    [error, fail] = useState(""),
    [version, reload] = useState(0);
  useEffect(() => {
    let active = true;
    fail("");
    list([]);
    request("lab-sources")
      .then((items) => {
        if (active) list(items.items);
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [version]);
  const source = sources.find((s) => s.id === selected);
  return (
    <section aria-label="参照専用の作成元">
      <p>
        別環境から受け取った資料を保管し、同じ資料から複数のラボを作成できます。作成元への機器接続は行いません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {!setup && (
        <>
          <label htmlFor="lab-source">資料の作成元（参照専用）</label>
          <FormSelect
            id="lab-source"
            value={source?.id || ""}
            onChange={(_, v) => choose(v)}
          >
            <FormSelectOption value="" label="作成元を選択" />
            {sources.map((s) => (
              <FormSelectOption
                key={s.id}
                value={s.id}
                label={s.name + " ／ " + s.id}
              />
            ))}
          </FormSelect>
        </>
      )}
      <Button variant="secondary" onClick={() => prepare(!setup)}>
        {setup ? "登録を閉じる" : "参照専用 Project を準備"}
      </Button>
      {setup ? (
        <LabSetup
          reference
          ready={(id) => {
            prepare(false);
            choose(id);
            reload((v) => v + 1);
          }}
        />
      ) : (
        source && <SourceMaterials key={source.id} source={source} />
      )}
    </section>
  );
}
function SourceMaterials({ source }: { source: Source }) {
  const { request, change } = useLabNavigation();
  const [data, set] = useState<{ items: Material[]; cli: string }>(),
    [id, select] = useState(""),
    [error, fail] = useState(""),
    [version, reload] = useState(0),
    [files, showFiles] = useState(false),
    [adding, add] = useState(false);
  useEffect(() => {
    let active = true;
    fail("");
    set(undefined);
    request("projects/" + source.id + "/source-material")
      .then((res) => {
        if (active) set(res);
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [version, source.id]);
  const item = data?.items.find((i) => i.id === id);
  return (
    <section style={{ overflowWrap: "anywhere" }}>
      {error && <Alert isInline variant="danger" title={error} />}
      {source.can_import ? (
        <Button
          variant="secondary"
          onClick={() => {
            select("");
            showFiles(false);
            add(!adding);
          }}
        >
          {adding ? "資料の追加を閉じる" : "Package を追加"}
        </Button>
      ) : (
        <p>追加には取込権限が必要です。</p>
      )}
      {source.can_import && (
        <Button
          variant="secondary"
          onClick={() => {
            select("");
            add(false);
            showFiles(!files);
          }}
        >
          {files ? "ファイルの追加を閉じる" : "外部 Config・show ログを追加"}
        </Button>
      )}
      {files && data && (
        <ExternalFiles
          source={source}
          items={data.items}
          done={(material) => {
            select(material || "");
            showFiles(false);
            reload((v) => v + 1);
          }}
        />
      )}
      {adding && (
        <EvidenceImport
          project={source.id}
          reference={source.name}
          request={request}
          manage={change}
        />
      )}
      <Button
        variant="link"
        onClick={() => {
          showFiles(false);
          add(false);
          select("");
          reload((v) => v + 1);
        }}
      >
        資料一覧を更新
      </Button>
      {data && !files && !adding && (
        <>
          <CliCode label="同等の CLI" code={data.cli} />
          {data.items.length ? (
            <>
              <label htmlFor="lab-material">
                資料世代（受領日時 ／ 機器数 ／ 識別子）
              </label>
              <FormSelect
                id="lab-material"
                value={id}
                onChange={(_, v) => select(v)}
              >
                <FormSelectOption value="" label="資料世代を選択" />
                {data.items.map((i) => (
                  <FormSelectOption
                    key={i.id}
                    value={i.id}
                    label={
                      (i.archive_sha256 ? "生成用 ／ " : "観測のみ ／ ") +
                      i.received_at +
                      " ／ " +
                      i.hosts.length +
                      " 台 ／ " +
                      i.id.slice(0, 12)
                    }
                  />
                ))}
              </FormSelect>
            </>
          ) : (
            <p>登録済みの資料はありません。</p>
          )}
          {item && (
            <>
              <p>
                作成元　{source.name} ／ 資料世代　{item.id}
              </p>
              <p>対象機器　{item.hosts.join("、")}</p>
              <p>
                資料作成　{item.created_at} ／ 受領　{item.received_at}
              </p>
              {item.acquisitions && (
                <details>
                  <summary>機器別の Config 取得日時</summary>
                  {Object.entries(item.acquisitions).map(([host, time]) => (
                    <p key={host}>
                      {host} ／ {time || "取得日時不明"}
                    </p>
                  ))}
                </details>
              )}
              {item.provenance.observations?.map((o) => (
                <p key={o.host + o.command}>
                  観測資料から採用　{o.host} ／ {o.command} ／{" "}
                  {o.acquired_at || "取得日時不明"}
                </p>
              ))}
              {item.provenance.rows && <Rows rows={item.provenance.rows} />}
              <LinkDetails rows={item.provenance.link_details} />
              {item.provenance.included?.length ? (
                <p>旧世代から明示採用　{item.provenance.included.join("、")}</p>
              ) : null}
              {!item.archive_sha256 ? (
                <p>観測のみ。生成には完全な Config が必要です。</p>
              ) : source.can_export ? (
                <PackageCopy
                  key={item.id}
                  reference
                  ident={item.id}
                  sourceProject={source.id}
                  file={{ sha256: item.archive_sha256 }}
                  mixed={false}
                  request={request}
                />
              ) : (
                <p>ラボへの受渡しには機密情報の持出し権限が必要です。</p>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

type LinkDetail = {
  host: string;
  port: string;
  peer: string | null;
  peer_port: string | null;
  sources: string[];
  reverse: boolean;
  confirmed: boolean;
  conflict: boolean;
};
function LinkDetails({ rows }: { rows?: LinkDetail[] }) {
  if (!rows?.length) return null;
  return (
    <details>
      <summary>ポート別の根拠（{rows.length} 方向）</summary>
      <ul>
        {rows.map((row, i) => (
          <li key={i}>
            {row.host} {row.port} →{" "}
            {row.peer ? row.peer + " " + row.peer_port : "対向機器は範囲外"}
            {" ／ "}
            {row.sources.join("・")} ／ {row.reverse ? "双方向" : "片方向"}
            {" ／ "}
            {row.confirmed ? "確定" : "候補"}
            {row.conflict && (
              <strong> ／ 接続先の不一致を確認してください</strong>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}
type RecordRow = {
  file: number;
  command: string;
  host: string;
  status: string;
  acquired_at: string | null;
  version?: string;
  neighbors?: Record<string, string>[];
  time_source?: string;
  redactions?: number;
  start: number;
  end: number;
};
const statuses: Record<string, string> = {
  ready: "確認済み",
  partial: "部分 Config",
  unsupported: "対象外のコマンド",
  unparsed: "解析できません",
  conflict: "機器名が競合",
  identity: "機器名を照合できません",
  duplicate: "同一機器・コマンドが重複",
  truncated: "終端なし",
  empty: "出力なし",
  failed: "エラーまたはページ送りあり",
};
function Rows({ rows }: { rows: RecordRow[] }) {
  return (
    <ul>
      {rows.map((r, i) => (
        <li key={i}>
          入力 {r.file} {r.start && "（" + r.start + "～" + r.end + " 行）"}　
          {r.host} ／ {r.command} {r.version} ／{" "}
          {statuses[r.status] || r.status} ／ {r.acquired_at || "取得日時不明"}{" "}
          {r.time_source === "operator"
            ? "（申告）"
            : r.time_source === "header"
              ? "（原文）"
              : ""}
          {r.neighbors?.map((n, j) => (
            <p key={j}>
              {n["Local Port id"]} → {n["System Name"]} ／ {n["Port id"]}
            </p>
          ))}
          {r.redactions ? "／ 秘密値除去 " + r.redactions + " 件" : ""}
        </li>
      ))}
    </ul>
  );
}
function ExternalFiles({
  source,
  items,
  done,
}: {
  source: Source;
  items: Material[];
  done: (id?: string) => void;
}) {
  const { request } = useLabNavigation();
  const [inputs, setInputs] = useState<File[]>([]),
    [time, setTime] = useState(""),
    [base, setBase] = useState(""),
    [mapping, setMapping] = useState<File>(),
    [error, fail] = useState(""),
    [busy, wait] = useState(false),
    [report, show] = useState<any>(),
    [ack, confirm] = useState(false);
  function reset() {
    show(undefined);
    confirm(false);
    fail("");
  }
  async function send(save: boolean) {
    if (busy) return;
    wait(true);
    fail("");
    try {
      if (
        inputs.length > 128 ||
        inputs.reduce((n, f) => n + f.size, 0) > 16 * 1024 ** 2 ||
        (mapping?.size || 0) > 262144
      )
        throw Error(
          "入力は合計 16 MiB、128 件以内、対応表は 256 KiB 以内です。",
        );
      const read = async (f: File) =>
        new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(
          await f.arrayBuffer(),
        );
      const result = await request("projects/" + source.id + "/source-files", {
        request_key: crypto.randomUUID(),
        files: await Promise.all(inputs.map(read)),
        mapping: mapping ? await read(mapping) : null,
        acquired_at: time.trim() || null,
        include_from: base || null,
        ...(save ? { accept: report.data.sha256, confirm_source: ack } : {}),
      });
      show(result);
    } catch (e) {
      reset();
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  const data = report?.data;
  return (
    <fieldset className="lab-source-groups" disabled={busy}>
      <legend>外部資料を「{source.name}」へ登録</legend>
      <p>
        NX-OS の完全な running-config または prompt
        付き端末ログを選択します。台帳は任意です。機器への接続は行いません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {!data?.id && (
        <>
          <label>
            Config・端末ログ（UTF-8、複数可）
            <input
              type="file"
              multiple
              onChange={(e) => {
                reset();
                setInputs(Array.from(e.target.files || []));
              }}
            />
          </label>
          <label>
            機器対応表（任意の YAML）
            <input
              type="file"
              onChange={(e) => {
                reset();
                setMapping(e.target.files?.[0]);
              }}
            />
          </label>
          <label>
            取得日時（原文の日時がない入力に共通、不明なら空欄）
            <input
              value={time}
              placeholder="2026-12-24T10:00:00+09:00"
              onChange={(e) => {
                reset();
                setTime(e.target.value);
              }}
            />
          </label>
          <label>
            併せて使う登録済みの資料（任意）
            <select
              value={base}
              onChange={(e) => {
                reset();
                setBase(e.target.value);
              }}
            >
              <option value="">含めない（過去の資料は保持）</option>
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.received_at} ／ {item.id.slice(0, 12)}{" "}
                  {item.archive_sha256
                    ? "の未入力機器を含める"
                    : "の観測結果を今回の Config に関連付ける"}
                </option>
              ))}
            </select>
          </label>
          <Button
            isDisabled={!inputs.length || busy}
            onClick={() => send(false)}
          >
            ファイルと機器の対応を確認
          </Button>
        </>
      )}
      {report && (
        <>
          <p>
            CLI の input-N.txt は選択順のファイル、mapping.yaml
            は機器対応表に置き換えてください。
          </p>
          <CliCode label="同等の CLI" code={report.cli} />
          {data.id ? (
            <>
              <p role="status">資料を登録しました。資料世代　{data.id}</p>
              {data.archive_sha256 && (
                <Button onClick={() => done(data.id)}>
                  この世代からラボを作成
                </Button>
              )}
              <Button variant="link" onClick={() => done()}>
                作成元の一覧へ
              </Button>
            </>
          ) : (
            <>
              <Rows rows={data.rows} />
              <p>
                結線の根拠　LLDP {data.links.lldp} 件 ／ description{" "}
                {data.links.description} 件 ／ 確定 {data.links.confirmed} 件 ／
                候補 {data.links.candidates} 件 ／ 曖昧 {data.links.ambiguous}{" "}
                件
              </p>
              <LinkDetails rows={data.link_details} />
              {data.observations.map(
                (o: {
                  host: string;
                  command: string;
                  acquired_at: string | null;
                }) => (
                  <p key={o.host + o.command}>
                    観測資料から採用　{o.host} ／ {o.command} ／{" "}
                    {o.acquired_at || "取得日時不明"}
                  </p>
                ),
              )}
              {Object.entries(data.groups).map(([host, g]: [string, any]) => (
                <p key={host}>
                  {host} ／ Site {g.site || "未指定"} ／ Fabric{" "}
                  {g.fabric_ids.join("、") || "未指定"} ／ ロール{" "}
                  {g.role || "未指定"}
                </p>
              ))}
              {data.included.length > 0 && (
                <p>旧世代から含める機器　{data.included.join("、")}</p>
              )}
              {data.unresolved_management.length > 0 && (
                <p>
                  mgmt0 の IPv4 が不明または重複　
                  {data.unresolved_management.join("、")}
                </p>
              )}
              {data.missing.length > 0 && (
                <p>Config 不足　{data.missing.join("、")}</p>
              )}
              {data.mode === "hold" ? (
                <Alert
                  isInline
                  variant="warning"
                  title="登録を保留しました。ファイルまたは対応表を修正し、再確認してください。"
                />
              ) : (
                <>
                  <label>
                    <input
                      type="checkbox"
                      checked={ack}
                      onChange={(e) => confirm(e.target.checked)}
                    />
                    {data.mode === "observation"
                      ? "観測のみで生成できないことと登録先を確認した"
                      : "Config が完全で、機器情報と秘密値除去後の設定をこの作成元に開示できることを確認した"}
                  </label>
                  <Button isDisabled={!ack || busy} onClick={() => send(true)}>
                    資料世代を登録
                  </Button>
                </>
              )}
            </>
          )}
        </>
      )}
    </fieldset>
  );
}
