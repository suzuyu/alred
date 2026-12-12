import { DefinitionPublication } from "./DefinitionPublication";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  TextArea,
  Title,
} from "@patternfly/react-core";

import { SSHBastionFields } from "./SSHBastionFields";
import { SSHBastionTrust } from "./SSHBastionTrust";

type Request = (path: string, body?: object, revision?: number) => Promise<any>;
const names: Record<string, string> = {
  ssh_bastion: "SSH 接続先・踏み台",
  transceiver_catalog: "ケーブル対応表（SFP）",
  cable_colors: "Datacenter 別ケーブル色ルール",
  DataCenterName: "Datacenter 名",
  Category: "用途（Common は共通）",
  Media: "媒体",
  Specification: "規格",
  Color: "色",
  Connector: "コネクタ",
  MaxGbps: "最大速度（Gbps）",
  Compatibility: "機種互換性（UNVERIFIED）",
  SourceURL: "仕様の出典 URL",
  CheckedOn: "仕様の確認日",
  location_rules: "location 読み取りルール",
  default_output: "Config 生成時の既定ルール ID",
  rules: "読み取りルール",
  pattern: "正規表現（9 項目の名前付き capture）",
  output_template: "Config の出力形式",
  read_only: "読み取り専用",
  revision: "定義の版",
  evidence_import: "Evidence Package 受領上限",
  archive_bytes: "圧縮ファイル上限（bytes）",
  total_bytes: "展開合計上限（bytes）",
  member_bytes: "展開ファイル単体上限（bytes）",
  depth: "展開パスの最大階層",
  ratio: "最大展開比率",
  seconds: "検証・取込の時間上限（秒）",
  config_storage: "Config 保存設定",
  git: "Git 保存",
  enabled: "自動保存を有効化",
  content: "保存方式",
  health_observation: "正常性確認の観測関係",
  reviewed_at: "関係の確認日時（timezone 付き）",
  max_age_hours: "有効期間（時間）",
  origin: "Origin（vPC pair は同一値）",
  services: "観測サービス ID",
  peers: "必須の冗長 peer",
  route_reflectors: "関連 EVPN RR",
  roles: "Role（機器の役割）",
  sites: "Site",
  fabrics: "Fabric・基盤",
  mappings: "名前・インターフェース変換",
  description_rules: "Description 読み取り規則",
  device_groups: "デバイスグループ",
  role_detection: "Role 検出",
  site_detection: "Site 検出",
  fabric_detection: "Fabric 種別の検出",
  infrastructure_detection: "基盤の検出",
  fabric_instances: "Fabric インスタンス",
  position_matches: "位置で一致（0 始まり）",
  pos: "位置（0 始まり）",
  value: "一致する文字列",
  contains: "部分一致",
  startswith: "前方一致",
  endswith: "後方一致",
  priority: "描画優先度",
  devices: "対象機器",
  groups: "子グループ",
  regex: "正規表現",
  name: "名前",
  node_name_map: "ホスト名の変換",
  interface_name_map: "インターフェース名の変換",
  exclude_interfaces: "除外インターフェース",
  exclude_node_name_contains: "除外ホスト名（部分一致）",
  display_name: "表示名",
  functions: "Function",
  required: "必須",
  optional: "任意",
  schema_version: "Schema version",
  host_overrides: "ホスト個別指定",
  selector: "選択条件",
  members: "固定メンバー",
  infrastructure: "基盤 ID",
  fabric_type: "Fabric 種別",
  fabric_types: "Fabric 種別",
  infrastructures: "基盤",
  function_expectation_rules: "Function 期待値ルール",
};
const templates: Record<string, any> = {
  schema_version: 1,
  role_detection: {},
  site_detection: {},
  fabric_detection: {},
  infrastructure_detection: {},
  fabric_instances: {},
  host_overrides: {},
  node_name_map: {},
  interface_name_map: {},
  exclude_interfaces: [],
  exclude_node_name_contains: [],
  description_rules: [],
  device_groups: {},
  devices: [],
  groups: [],
  position_matches: [],
  contains: [],
  startswith: [],
  endswith: [],
  priority: 40,
  display_name: "",
  functions: {},
  expectation: "optional",
  required_when: { contains: [] },
  optional_when: { contains: [] },
  forbidden_when: { contains: [] },
  required: [],
  optional: [],
  function_expectation_rules: {},
  selector: {},
  members: [],
  infrastructures: [],
  sites: [],
  roles: [],
  fabric_types: [],
  infrastructure: "",
  fabric_type: "",
};
const clone = (v: any) => JSON.parse(JSON.stringify(v));
function entry(path: string, list: boolean): any {
  const key = path.split("/").pop()!;
  if (
    [
      "role_detection",
      "site_detection",
      "fabric_detection",
      "infrastructure_detection",
    ].includes(key)
  )
    return { contains: [] };
  if (key === "functions") return { expectation: "optional" };
  if (key === "function_expectation_rules")
    return { required_when: { contains: [] } };
  if (key === "device_groups") return { devices: [] };
  if (key === "fabric_instances")
    return { display_name: "", selector: { sites: [] } };
  if (key === "host_overrides") return { infrastructure: "", fabric_type: "" };
  if (key === "position_matches") return { pos: 0, value: "" };
  if (key === "entries" && path.startsWith("transceiver_catalog/"))
    return {
      PID: "",
      Connector: "",
      Media: "MMF",
      Specification: "",
      MaxGbps: "",
      SourceURL: "",
      CheckedOn: "",
      Compatibility: "UNVERIFIED",
    };
  if (key === "rules" && path.startsWith("cable_colors/"))
    return {
      DataCenterName: "",
      Category: "Common",
      Media: "MMF",
      Specification: "",
      Color: "",
    };
  if (key === "rules" && path.startsWith("location_rules/"))
    return { id: "new-rule", pattern: "", read_only: true };
  if (key === "description_rules")
    return { name: "", regex: "(?P<remote_host>[A-Za-z0-9._-]+)" };
  return list ? "" : "";
}
function templateFor(path: string, key: string) {
  const parent = path.split("/").pop()!;
  if (path === "health_observation/devices")
    return { origin: "", services: [], peers: [], route_reflectors: [] };
  if (
    [
      "role_detection",
      "site_detection",
      "infrastructure_detection",
      "fabric_detection",
      "fabric_instances",
      "device_groups",
      "functions",
      "function_expectation_rules",
      "host_overrides",
      "node_name_map",
      "interface_name_map",
    ].includes(parent)
  )
    return entry(path, false);
  return Object.hasOwn(templates, key)
    ? clone(templates[key])
    : entry(path, false);
}
function Fields({
  value,
  path,
  onChange,
  hosts,
}: {
  value: any;
  path: string;
  onChange: (v: any) => void;
  hosts: string[];
}) {
  const [key, setKey] = useState("");
  if (Array.isArray(value))
    return (
      <div className="definition-fields">
        {path.endsWith("/devices") && hosts.length > 0 && (
          <details>
            <summary>公開台帳から機器を選択</summary>
            {hosts.map((h) => (
              <Checkbox
                key={h}
                id={`${path}-${h}`}
                label={h}
                isChecked={value.includes(h)}
                onChange={(_, yes) =>
                  onChange(
                    yes
                      ? [...new Set([...value, h])]
                      : value.filter((x) => x !== h),
                  )
                }
              />
            ))}
          </details>
        )}
        {value.map((v, i) => (
          <div className="definition-item" key={i}>
            <Fields
              value={v}
              path={`${path}/${i + 1}`}
              hosts={hosts}
              onChange={(n) =>
                onChange(value.map((old, j) => (i === j ? n : old)))
              }
            />
            <Button
              variant="link"
              aria-label={`${path} ${i + 1} を削除`}
              onClick={() => onChange(value.filter((_, j) => j !== i))}
            >
              削除
            </Button>
            <Button
              variant="link"
              isDisabled={i === 0}
              onClick={() => {
                const n = [...value];
                [n[i - 1], n[i]] = [n[i], n[i - 1]];
                onChange(n);
              }}
            >
              上へ
            </Button>
          </div>
        ))}
        <Button
          variant="secondary"
          onClick={() => onChange([...value, entry(path, true)])}
        >
          {names[path.split("/").pop()!] || path.split("/").pop()} に行を追加
        </Button>
      </div>
    );
  if (value !== null && typeof value === "object")
    return (
      <div className="definition-fields">
        {Object.entries(value).map(([k, v]) => (
          <div className="definition-item" key={k}>
            {v !== null && typeof v === "object" ? (
              <details open>
                <summary>
                  {path === "evidence_import" && k === "members"
                    ? "展開ファイル数上限"
                    : names[k] || k}{" "}
                  <small>({k})</small>
                </summary>
                <Fields
                  value={v}
                  path={`${path}/${k}`}
                  hosts={hosts}
                  onChange={(n) => onChange({ ...value, [k]: n })}
                />
              </details>
            ) : (
              <FormGroup
                label={
                  path === "evidence_import" && k === "members"
                    ? "展開ファイル数上限"
                    : names[k] || k
                }
                fieldId={`${path}/${k}`}
              >
                <Fields
                  value={v}
                  path={`${path}/${k}`}
                  hosts={hosts}
                  onChange={(n) => onChange({ ...value, [k]: n })}
                />
              </FormGroup>
            )}
            <Button
              variant="link"
              aria-label={`${path}/${k} を削除`}
              onClick={() => {
                const n = { ...value };
                delete n[k];
                onChange(n);
              }}
            >
              項目を削除
            </Button>
          </div>
        ))}
        <div className="definition-add">
          <TextInput
            aria-label={`${path} 追加する項目名`}
            placeholder="項目名・グループ名"
            value={key}
            onChange={(_, v) => setKey(v)}
            list="definition-keys"
          />
          <Button
            isDisabled={
              !key.trim() ||
              Object.hasOwn(value, key) ||
              ["__proto__", "constructor", "prototype"].includes(key)
            }
            variant="secondary"
            onClick={() => {
              onChange({
                ...value,
                [key]: templateFor(path, key),
              });
              setKey("");
            }}
          >
            項目を追加
          </Button>
        </div>
      </div>
    );
  if (path === "config_storage/git/content")
    return (
      <FormSelect
        aria-label={path}
        value={String(value)}
        onChange={(_, v) => onChange(v)}
      >
        <FormSelectOption value="sanitized" label="秘密値除去版（推奨）" />
        <FormSelectOption
          value="verbatim"
          label="原文版（秘密値を含む可能性あり）"
        />
      </FormSelect>
    );
  if (typeof value === "boolean")
    return (
      <Checkbox
        id={path}
        aria-label={path}
        isChecked={value}
        onChange={(_, v) => onChange(v)}
      />
    );
  return (
    <TextInput
      id={path}
      aria-label={path}
      type={typeof value === "number" ? "number" : "text"}
      value={value === null ? "" : String(value)}
      onChange={(_, v) => onChange(typeof value === "number" ? Number(v) : v)}
    />
  );
}
export function DefinitionEditor({
  request,
  projectId,
  onlyKind,
  preferredFabric,
}: {
  request: Request;
  projectId: string;
  onlyKind?: string;
  preferredFabric?: string;
}) {
  const [sources, setSources] = useState<any[]>([]),
    [id, setId] = useState(""),
    [current, setCurrent] = useState<any>(null),
    [doc, setDoc] = useState<any>(null),
    [preview, setPreview] = useState<any>(null),
    [upload, setUpload] = useState<string | null>(null);
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [sample, setSample] = useState(""),
    [matches, setMatches] = useState<any>(null);
  const [yamlDraft, setYamlDraft] = useState<string | null>(null);
  const [publicationOpen, setPublicationOpen] = useState(false);
  const canPublish =
    current?.scope === "Project" &&
    ["roles", "sites", "fabrics"].includes(current?.kind);
  const query = projectId ? `?project=${encodeURIComponent(projectId)}` : "";
  const base = `admin/definitions/${id}`;
  const body = () => ({
    project: projectId || null,
    revision: current.revision,
    document: doc || {},
    upload,
  });
  function clear() {
    setPublicationOpen(false);
    setYamlDraft(null);
    setPreview(null);
    setError("");
    setMessage("");
    setMatches(null);
    setPassword("");
  }
  async function read(ident = id) {
    const v = await request(`admin/definitions/${ident}${query}`);
    setCurrent(v);
    setDoc(v.document);
    setUpload(null);
    clear();
  }
  useEffect(() => {
    let active = true;
    setId("");
    setCurrent(null);
    setDoc(null);
    clear();
    request(`admin/definitions${query}`)
      .then((v) => {
        if (active) {
          const items = v.items.filter((s: any) =>
            onlyKind
              ? s.kind === onlyKind &&
                (onlyKind !== "device_groups" || s.scope !== "サーバー共通")
              : s.kind !== "ssh_bastion",
          );
          setSources(items);
          const preferred =
            preferredFabric &&
            items.find(
              (s: any) =>
                s.kind === "device_groups" &&
                s.path.endsWith(
                  `/fabrics/${preferredFabric}/device-groups.yaml`,
                ),
            );
          if (preferred) setId(preferred.id);
          else if (onlyKind && items.length === 1) setId(items[0].id);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [projectId, onlyKind, preferredFabric]);
  useEffect(() => {
    let active = true;
    setCurrent(null);
    setDoc(null);
    clear();
    if (id)
      request(base + query)
        .then((v) => {
          if (active) {
            setCurrent(v);
            setDoc(v.document);
            setUpload(null);
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [id, projectId]);
  async function perform(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  function download(text: string, suffix = "yaml") {
    const url = URL.createObjectURL(
      new Blob([text], { type: "text/yaml;charset=utf-8" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = `${current.kind}.${suffix}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <section>
      <Title headingLevel={onlyKind === "device_groups" ? "h2" : "h1"}>
        {onlyKind === "device_groups"
          ? "Device Group 設定"
          : onlyKind === "ssh_bastion"
            ? "SSH 接続先・踏み台"
            : "定義ファイルの編集"}
      </Title>
      {onlyKind === "device_groups" ? (
        <p>
          Fabric 内のグループは Fabric の保存先、共用するグループは Project
          の保存先を選びます。 フォームと YAML
          のどちらでも編集できます。差分確認と本人確認の後に保存してください。
          保存後は VLAN
          割当方針の画面を開き直すと候補へ反映されます。機器台帳の再公開は不要です。
          既存の割当方針が参照するグループを変更した場合は、割当方針側で影響を確認して保存してください。
        </p>
      ) : onlyKind === "ssh_bastion" ? (
        <p>
          admin 専用です。接続先と 1
          段の踏み台経路を管理します。秘密値は保存せず、鍵は管理ディレクトリ内のファイル参照で指定します。CLI
          と Web の「収集・正常性確認」「直接 Config
          投入」「設定保存」で選択できます。承認済み Overlay でも before
          の経路を継承します。保存しても接続は実行しません。
        </p>
      ) : (
        <p>
          admin
          専用です。定義の保存と、公開済み台帳への反映は別操作です。既存台帳・IAM・実行中の対象を自動変更しません。
        </p>
      )}
      {error && <Alert isInline variant="danger" title={error} />}{" "}
      {message && <Alert isInline variant="success" title={message} />}
      <fieldset disabled={busy} style={{ border: 0, minWidth: 0, padding: 0 }}>
        <FormGroup label="編集する定義・保存先" fieldId="definition-source">
          <FormSelect
            id="definition-source"
            value={id}
            onChange={(_, v) => setId(v)}
          >
            <FormSelectOption value="" label="選択してください" />
            {sources.map((s) => (
              <FormSelectOption
                key={s.id}
                value={s.id}
                label={`${s.scope} / ${names[s.kind]} / ${s.path}`}
              />
            ))}
          </FormSelect>
        </FormGroup>
        {current && (
          <>
            <p style={{ overflowWrap: "anywhere" }}>
              適用範囲：{current.scope} / 保存先：{current.path}
              <br />
              元の版：{current.revision}
            </p>
            {current.revision === "missing" && (
              <Alert
                isInline
                variant="info"
                title="保存時に表示中のパスへ新規作成します。組み込み定義自体は変更しません。"
              />
            )}
            {current.error && (
              <Alert
                isInline
                variant="warning"
                title={`既存ファイルはフォームで編集できません。原本を確認し、YAML 直接編集または修正した候補のアップロードを利用してください。${current.error}`}
              />
            )}
            <Button variant="secondary" onClick={() => perform(() => read())}>
              保存先を再読込
            </Button>{" "}
            <Button variant="secondary" onClick={() => download(current.yaml)}>
              原本 YAML をダウンロード
            </Button>
            {current.csv && (
              <Button
                variant="secondary"
                onClick={() => download(current.csv, "csv")}
              >
                原本 CSV をダウンロード
              </Button>
            )}
            {current.csv_error && (
              <Alert isInline variant="warning" title={current.csv_error} />
            )}
            {["transceiver_catalog", "cable_colors"].includes(current.kind) && (
              <p>
                アップロードは全行の置換候補です。差分を確認してから保存してください。SFP
                仕様は機種・OS・配線条件での互換性を保証しません。色は
                Datacenter・用途・媒体・規格で指定します。
              </p>
            )}
            <details>
              <summary>原本 YAML（読取専用）</summary>
              <pre className="definition-code">{current.yaml}</pre>
            </details>
            <Button
              variant="secondary"
              onClick={() =>
                perform(async () => {
                  const value = doc
                    ? await request(base + "/preview", body())
                    : current;
                  clear();
                  setYamlDraft(value.yaml);
                })
              }
            >
              YAML を直接編集
            </Button>
            {yamlDraft !== null && (
              <section aria-label="YAML 直接編集">
                <p>
                  検証してフォームへ反映してから、差分を確認して保存します。反映だけでは保存されません。
                </p>
                <TextArea
                  aria-label="編集する YAML"
                  value={yamlDraft}
                  rows={18}
                  onChange={(_, text) => {
                    setYamlDraft(text);
                    setPreview(null);
                    setError("");
                  }}
                />
                <Button
                  onClick={() =>
                    perform(async () => {
                      const value = await request(base + "/preview", {
                        ...body(),
                        document: {},
                        upload: yamlDraft,
                        upload_format: "yaml",
                      });
                      setDoc(value.document);
                      setUpload(value.yaml);
                      clear();
                      setMessage(
                        "YAML を検証してフォームへ反映しました。まだ保存していません。",
                      );
                    })
                  }
                >
                  検証してフォームへ反映
                </Button>
                <Button variant="link" onClick={() => setYamlDraft(null)}>
                  YAML 編集を取消
                </Button>
              </section>
            )}
            <FormGroup
              label={
                ["transceiver_catalog", "cable_colors"].includes(current.kind)
                  ? "YAML／CSV を候補としてアップロード（全置換・64 KiB 以下）"
                  : "YAML を候補としてアップロード（64 KiB 以下）"
              }
              fieldId="definition-upload"
            >
              <input
                id="definition-upload"
                disabled={yamlDraft !== null}
                type="file"
                accept={
                  ["transceiver_catalog", "cable_colors"].includes(current.kind)
                    ? ".yaml,.yml,.csv"
                    : ".yaml,.yml"
                }
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (!f) return;
                  void perform(async () => {
                    if (f.size > 65536)
                      throw Error("64 KiB 以下にしてください。");
                    const text = await f.text();
                    const result = await request(base + "/preview", {
                      ...body(),
                      upload: text,
                      upload_format: f.name.toLowerCase().endsWith(".csv")
                        ? "csv"
                        : "yaml",
                      document: {},
                    });
                    setDoc(result.document);
                    setUpload(result.yaml);
                    setPreview(null);
                    setMessage(
                      "候補を読み込みました。差分確認後に保存してください。",
                    );
                  });
                  e.target.value = "";
                }}
              />
            </FormGroup>
            <fieldset
              disabled={yamlDraft !== null}
              style={{ border: 0, padding: 0, minWidth: 0 }}
            >
              {doc && (
                <>
                  <datalist id="definition-keys">
                    {Object.keys(templates).map((k) => (
                      <option key={k} value={k}>
                        {current.kind === "evidence_import" && k === "members"
                          ? "展開ファイル数上限"
                          : names[k] || k}
                      </option>
                    ))}
                  </datalist>
                  {current.kind === "ssh_bastion" ? (
                    <SSHBastionFields
                      sourceId={current.id}
                      request={request}
                      value={doc}
                      onChange={(v) => {
                        setDoc(v);
                        clear();
                      }}
                    />
                  ) : current.kind === "device_groups" ? (
                    <>
                      <FormGroup
                        label="グループ定義の名前"
                        fieldId="group-document-name"
                      >
                        <TextInput
                          id="group-document-name"
                          value={doc.metadata.name}
                          onChange={(_, v) => {
                            setDoc({
                              ...doc,
                              metadata: { ...doc.metadata, name: v },
                            });
                            clear();
                          }}
                        />
                      </FormGroup>
                      <p>
                        グループ名を追加し、対象機器と子グループを設定します。子グループは同じファイル内の名前で指定します。
                      </p>
                      <Fields
                        value={doc.spec.device_groups}
                        path="device_groups/spec/device_groups"
                        hosts={current.hosts || []}
                        onChange={(v) => {
                          setDoc({
                            ...doc,
                            spec: { ...doc.spec, device_groups: v },
                          });
                          clear();
                        }}
                      />
                    </>
                  ) : (
                    <Fields
                      value={doc}
                      path={current.kind}
                      hosts={current.hosts || []}
                      onChange={(v) => {
                        setDoc(v);
                        clear();
                      }}
                    />
                  )}
                </>
              )}
              {["description_rules", "location_rules"].includes(current.kind) &&
                doc && (
                  <>
                    <FormGroup
                      label={
                        current.kind === "location_rules"
                          ? "試験する location の値（コマンドを除く）"
                          : "試験する description"
                      }
                      fieldId="definition-sample"
                    >
                      <TextInput
                        id="definition-sample"
                        value={sample}
                        onChange={(_, v) => {
                          setSample(v);
                          setMatches(null);
                        }}
                      />
                    </FormGroup>
                    <Button
                      onClick={() =>
                        perform(async () =>
                          setMatches(
                            (
                              await request(base + "/probe", {
                                ...body(),
                                sample,
                              })
                            ).matches,
                          ),
                        )
                      }
                    >
                      読み取り規則を試験
                    </Button>
                    {matches && (
                      <pre className="definition-code">
                        {matches.length
                          ? JSON.stringify(matches, null, 2)
                          : "一致なし"}
                      </pre>
                    )}
                  </>
                )}
              <Button
                isDisabled={!doc}
                onClick={() =>
                  perform(async () => {
                    setPreview(await request(base + "/preview", body()));
                  })
                }
              >
                検証・差分を確認
              </Button>
              {preview && (
                <section aria-label="定義の保存確認">
                  <Title headingLevel="h2">保存する差分</Title>
                  {preview.impact?.revision && (
                    <details>
                      <summary>
                        選択 Project へ取り込んだ場合の分類差分（
                        {preview.impact.changes.length} 台）
                      </summary>
                      <p>
                        台帳の基準版：{preview.impact.revision}
                        。この保存では台帳へ反映しません。
                      </p>
                      <pre className="definition-code">
                        {JSON.stringify(preview.impact.changes, null, 2)}
                      </pre>
                    </details>
                  )}
                  <pre className="definition-code">
                    {preview.diff || "変更はありません。"}
                  </pre>
                  <details>
                    <summary>生成 YAML（読取専用）</summary>
                    <pre className="definition-code">{preview.yaml}</pre>
                    <Button onClick={() => download(preview.yaml)}>
                      生成 YAML をダウンロード
                    </Button>
                  </details>
                  {Object.keys(preview.expanded).length > 0 && (
                    <>
                      <h3>グループの展開結果</h3>
                      <pre className="definition-code">
                        {JSON.stringify(preview.expanded, null, 2)}
                      </pre>
                    </>
                  )}
                  <Alert
                    isInline
                    variant="warning"
                    title={
                      current.kind === "ssh_bastion"
                        ? "SSH 定義を更新します。固定済み経路が変わる場合は実行前の再確認が必要です。"
                        : "保存先ファイルを更新します。分類変更は「IAM と管理 → 機器台帳」で取込・差分確認・公開してください。"
                    }
                  >
                    サーバー共通の定義は既存 Project へ自動配布しません。CLI
                    はこのファイルを明示指定するか、従来の探索規則で参照します。既存
                    CLI の before／after
                    は元定義の変更により再検証で停止する場合があります。
                  </Alert>
                  <FormGroup label="変更理由" fieldId="definition-reason">
                    <TextInput
                      id="definition-reason"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                    />
                  </FormGroup>
                  <FormGroup
                    label="現在のパスワード（本人確認）"
                    fieldId="definition-password"
                  >
                    <TextInput
                      id="definition-password"
                      type="password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                    />
                  </FormGroup>
                  <Button
                    isDisabled={!reason.trim() || !password || !preview.diff}
                    onClick={() =>
                      perform(async () => {
                        await request(base + "/save", {
                          ...body(),
                          confirmation: preview.confirmation,
                          reason,
                          current_password: password,
                        });
                        await read();
                        setMessage(
                          "定義を保存しました。台帳は変更していません。",
                        );
                      })
                    }
                  >
                    確認した定義を保存
                  </Button>
                  {canPublish && (
                    <Button
                      isDisabled={!reason.trim() || !password || !preview.diff}
                      onClick={() =>
                        perform(async () => {
                          await request(base + "/save", {
                            ...body(),
                            confirmation: preview.confirmation,
                            reason,
                            current_password: password,
                          });
                          await read();
                          setPublicationOpen(true);
                        })
                      }
                    >
                      保存して反映内容を確認
                    </Button>
                  )}
                </section>
              )}
            </fieldset>
            {current.kind === "ssh_bastion" && (
              <SSHBastionTrust
                key={current.revision}
                request={request}
                current={current}
                dirty={
                  yamlDraft !== null ||
                  !!upload ||
                  JSON.stringify(doc) !== JSON.stringify(current.document)
                }
                onSaved={() => read()}
              />
            )}
            <details>
              <summary>保存履歴・復元</summary>
              <p>
                以前の本文を候補へ読み込み、差分確認後に新しい版として保存します。
              </p>
              {current.history.map((h: any) => (
                <div key={h.update_id}>
                  <p>
                    {new Date(h.at * 1000).toLocaleString()} / {h.actor} /{" "}
                    {h.outcome}
                  </p>
                  {[h.before, h.after]
                    .filter((v: string) => v !== "missing")
                    .map((rev: string, i: number) => (
                      <Button
                        key={`${rev}-${i}`}
                        variant="link"
                        onClick={() =>
                          perform(async () => {
                            const v = await request(
                              `${base}/history/${rev}${query}`,
                            );
                            setUpload(v.yaml);
                            setDoc(v.document);
                            clear();
                            setMessage(
                              "履歴を候補へ読み込みました。まだ保存していません。",
                            );
                          })
                        }
                      >
                        {i === 0 && h.before !== "missing"
                          ? "保存前"
                          : "保存後"}
                        を候補へ読み込む
                      </Button>
                    ))}
                </div>
              ))}
            </details>
          </>
        )}
      </fieldset>
      {canPublish &&
        yamlDraft === null &&
        upload === null &&
        JSON.stringify(doc) === JSON.stringify(current.document) && (
          <DefinitionPublication
            key={`${projectId}:${id}:${current.revision}`}
            project={projectId}
            open={publicationOpen}
            get={(path) => request(path)}
            change={async (path, body, revision) =>
              (await request(path, body, revision)).result
            }
          />
        )}
    </section>
  );
}
