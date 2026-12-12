import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
  TextArea,
  Title,
} from "@patternfly/react-core";
import { CliCode, InlineJob } from "./OfflineAnalysis";
import { BastionConnection } from "./BastionConnection";
type Request = (path: string, body?: object) => Promise<any>;
export function DirectChanges({
  project,
  scope,
  request,
  access,
  saveOnly,
  locationJob,
}: {
  project: string;
  scope: string;
  request: Request;
  access: string;
  saveOnly: boolean;
  locationJob?: string;
}) {
  const [rows, setRows] = useState<any[]>([]),
    [targets, setTargets] = useState<string[]>([]),
    [filter, setFilter] = useState(""),
    [configs, setConfigs] = useState<Record<string, string>>({});
  const [bastion, setBastion] = useState<any>(null);
  const [locationSource, setLocationSource] = useState("");
  const [inputMode, setInputMode] = useState("hosts");
  const [suffix, setSuffix] = useState(".cfg");
  const [fileMatch, setFileMatch] = useState("exact");
  const [inlineConfig, setInlineConfig] = useState("");
  const [writeMemory, setWriteMemory] = useState(false);
  const [username, setUsername] = useState(""),
    [password, setPassword] = useState(""),
    [enable, setEnable] = useState(""),
    [useEnable, setUseEnable] = useState(false),
    [port, setPort] = useState("22");
  const [protection, setProtection] = useState("default"),
    [errorPolicy, setErrorPolicy] = useState("strict"),
    [rules, setRules] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [cli, setCli] = useState(""),
    [ack, setAck] = useState(false),
    [confirmed, setConfirmed] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [inventoryLoading, setInventoryLoading] = useState(true);
  const generation = useRef(0);
  useEffect(() => {
    const ticket = ++generation.current;
    setRows([]);
    setInventoryLoading(!!project && !!scope);
    if (project && scope)
      void request(
        `projects/${project}/inventory?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (ticket === generation.current) setRows(v.rows);
        })
        .catch((e) => {
          if (ticket === generation.current) setError(e.message);
        })
        .finally(() => {
          if (ticket === generation.current) setInventoryLoading(false);
        });
    return () => {
      generation.current++;
    };
  }, [project, scope]);
  useEffect(() => {
    if (!locationJob || saveOnly || inventoryLoading) return;
    let active = true;
    reset();
    setBusy(true);
    void request(`jobs/${locationJob}/artifacts`)
      .then((v) => {
        if (!active) return;
        if (v.data?.kind !== "LocationConfigPlan")
          throw new Error("location 計画ではありません。");
        const selected = v.data.changes.filter(
          (c: any) => c.changed && rows.some((r) => r.hostname === c.hostname),
        );
        if (!selected.length)
          throw new Error("選択した Fabric に計画対象がありません。");
        setTargets(selected.map((c: any) => c.hostname));
        setConfigs(
          Object.fromEntries(
            selected.map((c: any) => [
              c.hostname,
              `snmp-server location ${c.after}\n`,
            ]),
          ),
        );
        setInputMode("location");
        setLocationSource(locationJob);
        setErrorPolicy("strict");
        setProtection("default");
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
  }, [locationJob, inventoryLoading]);
  function reset() {
    generation.current++;
    setPreview(null);
    setCli("");
    setAck(false);
    setConfirmed("");
    setError("");
  }
  const body = {
    bastion,
    scope_id: scope,
    location_plan_job:
      !saveOnly && inputMode === "location" ? locationSource || null : null,
    action: saveOnly ? "save" : "push",
    write_memory: !saveOnly && writeMemory,
    targets,
    configs: saveOnly
      ? {}
      : inputMode === "inline"
        ? Object.fromEntries(targets.map((h) => [h, inlineConfig]))
        : configs,
    username,
    ssh_port: Number(port),
    use_enable: useEnable,
    force: !saveOnly && protection === "force",
    include_line_vty_config: !saveOnly && protection === "vty",
    ignore_all_cli_errors: !saveOnly && errorPolicy === "ignore",
    allow_cli_error_patterns:
      !saveOnly && errorPolicy === "allow" ? rules : null,
  };
  async function prepare(cliOnly = false) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      const v = await request(`projects/${project}/direct-preview`, body);
      if (ticket !== generation.current) return;
      setCli(v.cli);
      if (!cliOnly) {
        setPreview({ ...v, request_key: crypto.randomUUID() });
        setAck(false);
        setConfirmed("");
      }
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  async function execute() {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      const v = await request(`projects/${project}/direct-jobs`, {
        ...body,
        confirmation: preview.confirmation,
        request_key: preview.request_key,
        password,
        enable_secret: useEnable ? enable : "",
      });
      if (ticket !== generation.current) return;
      setJob(v);
      setPreview(null);
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      setBastion((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
      setPassword("");
      setEnable("");
      if (ticket === generation.current) setBusy(false);
    }
  }
  async function upload(files: FileList | null) {
    reset();
    setConfigs({});
    if (!files) return;
    if (inputMode === "hosts" && !/^[-A-Za-z0-9_.]{0,32}$/.test(suffix)) {
      setError(
        "file suffix は英数字・ハイフン・アンダースコア・ドットの 32 文字以内です。",
      );
      return;
    }
    const ticket = generation.current;
    setBusy(true);
    try {
      let size = 0;
      const selected: Record<string, string> = {};
      for (const file of Array.from(files)) {
        size += file.size;
        if (file.size > 2 * 1024 ** 2 || size > 64 * 1024 ** 2)
          throw Error(
            "各 Config は 2 MiB 以下、合計 64 MiB 以下にしてください。",
          );
        if (inputMode === "common") {
          if (files.length !== 1 || !targets.length)
            throw Error(
              "対象機器を選択し、共通 Config を 1 ファイル指定してください。",
            );
          if (file.size * targets.length > 64 * 1024 ** 2)
            throw Error(
              "対象機器への展開後の Config 合計を 64 MiB 以下にしてください。",
            );
          const content = new TextDecoder("utf-8", { fatal: true }).decode(
            await file.arrayBuffer(),
          );
          for (const host of targets) selected[host] = content;
          break;
        }
        const matches = targets.filter((h) =>
          fileMatch === "exact"
            ? file.name === h + suffix
            : file.name.includes(h) && file.name.endsWith(suffix),
        );
        if (matches.length !== 1 || matches[0] in selected)
          throw Error(
            "ファイルと対象機器の対応が不明または重複しています。1 ファイルにつき 1 台、各機器につき 1 ファイルにしてください。",
          );
        const host = matches[0];
        selected[host] = new TextDecoder("utf-8", { fatal: true }).decode(
          await file.arrayBuffer(),
        );
      }
      if (ticket === generation.current) setConfigs(selected);
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  const visible = rows.filter((r) => r.hostname.includes(filter));
  return (
    <Card>
      <CardBody className="direct-change-form">
        <Title headingLevel="h1">
          {saveOnly ? "設定保存（write-memory）" : "直接 Config 投入"}
        </Title>
        {!project ? (
          <Alert
            isInline
            variant="info"
            title="Project と単一 Fabric を選択してください。"
          />
        ) : (
          <>
            <p>
              {saveOnly
                ? "現在の running config 全体を startup config へ保存します。作業外の未保存変更も対象になります。"
                : "機器別 Config を確認して投入します。直接投入には自動 rollback はありません。"}
            </p>
            <Alert
              isInline
              variant="info"
              title="単一 Fabric・NX-OS の直列実行"
            >
              共通 Config は対象機器ごとのファイルへ展開し、機器別 Config
              と同じ接続保護を適用します。投入後保存は明示的に選択できます。セット間並列と前後の正常性確認の自動連携は未対応です。
            </Alert>
            {error && (
              <Alert role="alert" isInline variant="danger" title={error} />
            )}
            <fieldset disabled={busy || inventoryLoading}>
              <legend>対象機器</legend>
              <label htmlFor="direct-filter">ホスト名の部分一致</label>
              <TextInput
                id="direct-filter"
                value={filter}
                onChange={(_, v) => setFilter(v)}
              />
              <Button
                variant="secondary"
                isDisabled={inputMode === "location"}
                onClick={() => {
                  reset();
                  setTargets(visible.map((r) => r.hostname));
                  setConfigs({});
                }}
              >
                表示中をすべて選択
              </Button>
              <Button
                variant="link"
                isDisabled={inputMode === "location"}
                onClick={() => {
                  reset();
                  setTargets([]);
                  setConfigs({});
                }}
              >
                選択を解除
              </Button>
              <p>
                選択 {targets.length} 台／表示 {visible.length} 台
              </p>
              <div className="direct-targets">
                {visible.map((r) => (
                  <Checkbox
                    id={`direct-host-${r.hostname}`}
                    key={r.hostname}
                    label={`${r.hostname} (${r.ip})`}
                    isDisabled={inputMode === "location"}
                    isChecked={targets.includes(r.hostname)}
                    onChange={(_, v) => {
                      reset();
                      setTargets(
                        v
                          ? [...targets, r.hostname]
                          : targets.filter((h) => h !== r.hostname),
                      );
                      setConfigs({});
                    }}
                  />
                ))}
              </div>
              {!saveOnly && (
                <>
                  <Title headingLevel="h2">Config 入力</Title>
                  <label htmlFor="direct-input-mode">入力方式</label>
                  <FormSelect
                    id="direct-input-mode"
                    value={inputMode}
                    onChange={(_, v) => {
                      reset();
                      setInputMode(v);
                      setLocationSource("");
                      setConfigs({});
                    }}
                  >
                    {!!locationSource && (
                      <FormSelectOption
                        value="location"
                        label="設置リストの生成元付き Config"
                      />
                    )}
                    <FormSelectOption
                      value="hosts"
                      label="機器別 Config（ファイル名で対応）"
                    />
                    <FormSelectOption
                      value="common"
                      label="共通 Config（選択機器へ同じ設定）"
                    />
                    <FormSelectOption
                      value="inline"
                      label="直接入力（選択機器へ同じ設定）"
                    />
                  </FormSelect>
                  {inputMode === "hosts" && (
                    <>
                      <label htmlFor="direct-file-suffix">file suffix</label>
                      <TextInput
                        id="direct-file-suffix"
                        value={suffix}
                        maxLength={32}
                        onChange={(_, v) => {
                          reset();
                          setSuffix(v);
                          setConfigs({});
                        }}
                      />
                      <label htmlFor="direct-file-match">
                        file と hostname の対応
                      </label>
                      <FormSelect
                        id="direct-file-match"
                        value={fileMatch}
                        onChange={(_, v) => {
                          reset();
                          setFileMatch(v);
                          setConfigs({});
                        }}
                      >
                        <FormSelectOption
                          value="exact"
                          label="hostname 完全一致 + suffix（既定）"
                        />
                        <FormSelectOption
                          value="contains"
                          label="filename に hostname を含む + suffix"
                        />
                      </FormSelect>
                    </>
                  )}
                  {inputMode === "location" ? (
                    <Alert
                      isInline
                      variant="info"
                      title="生成元を引き継いでいます。確認時に Config・機器 ID・台帳版を照合し、投入前後に機器の location を検証します。入力方式を変えると生成元の引継ぎを解除します。"
                    />
                  ) : inputMode === "inline" ? (
                    <>
                      <label htmlFor="direct-inline-config">
                        投入する Config
                      </label>
                      <TextArea
                        id="direct-inline-config"
                        value={inlineConfig}
                        onChange={(_, v) => {
                          reset();
                          setInlineConfig(v);
                        }}
                        rows={12}
                      />
                      <p>
                        選択した全機器へ同じ内容を投入します。入力内容は確認時にサーバーの非公開領域へ保存します。投入ログと同様に、現時点では自動削除せず実行証跡として保持します。
                      </p>
                    </>
                  ) : (
                    <>
                      <label htmlFor="direct-config-files">
                        {inputMode === "common"
                          ? "共通 Config ファイル"
                          : "機器別ファイル（hostname.cfg）"}
                      </label>
                      <input
                        id="direct-config-files"
                        key={`${inputMode}:${suffix}:${fileMatch}:${targets.join(",")}`}
                        type="file"
                        multiple={inputMode === "hosts"}
                        onChange={(e) => void upload(e.target.files)}
                      />
                    </>
                  )}
                  <p>
                    ファイル名の照合後は hostname.cfg
                    に統一して保存します。同等の CLI
                    はこの保存済みファイルを使用します。
                  </p>
                  <ul>
                    {Object.keys(body.configs).map((h) => (
                      <li key={h}>{h}.cfg</li>
                    ))}
                  </ul>
                  <label htmlFor="direct-protection">接続保護</label>
                  <FormSelect
                    id="direct-protection"
                    value={protection}
                    onChange={(_, v) => {
                      reset();
                      setProtection(v);
                    }}
                  >
                    <FormSelectOption
                      value="default"
                      label="接続ユーザー・mgmt0・管理 VRF・SSH・VTY を保護（既定）"
                    />
                    <FormSelectOption
                      value="vty"
                      label="VTY の変更だけ許可（--include-line-vty-config）"
                    />
                    <FormSelectOption
                      value="force"
                      label="接続保護を解除（--force）"
                    />
                  </FormSelect>
                  {protection !== "default" && (
                    <Alert
                      isInline
                      variant="warning"
                      title="投入後に SSH 再接続できなくなる可能性があります。"
                    />
                  )}
                  <label htmlFor="direct-errors">CLI エラーの扱い</label>
                  <FormSelect
                    id="direct-errors"
                    value={errorPolicy}
                    onChange={(_, v) => {
                      reset();
                      setErrorPolicy(v);
                      if (v === "ignore") setWriteMemory(false);
                    }}
                  >
                    <FormSelectOption
                      value="strict"
                      label="エラーで停止（既定）"
                    />
                    <FormSelectOption
                      value="allow"
                      label="許可ルールに一致するエラーだけ継続"
                    />
                    <FormSelectOption
                      value="ignore"
                      label="全エラー無視（非推奨・自動保存不可）"
                    />
                  </FormSelect>
                  {errorPolicy === "allow" && (
                    <label>
                      CLI エラー許可ルール YAML
                      <textarea
                        aria-label="CLI エラー許可ルール YAML"
                        value={rules}
                        onChange={(e) => {
                          reset();
                          setRules(e.target.value);
                        }}
                        rows={5}
                      />
                    </label>
                  )}
                </>
              )}
              {!saveOnly && (
                <>
                  <Checkbox
                    id="direct-write-memory"
                    label="投入完了後に設定を保存する（--write-memory）"
                    isChecked={writeMemory}
                    isDisabled={errorPolicy === "ignore"}
                    onChange={(_, value) => {
                      reset();
                      setWriteMemory(value);
                    }}
                  />
                  {writeMemory && (
                    <Alert
                      isInline
                      variant="warning"
                      title="全対象の投入完了後に running config 全体を保存します。今回以外の未保存変更も含み、正常性確認は自動実行しません。"
                    />
                  )}
                </>
              )}
              <Title headingLevel="h2">機器への接続</Title>
              <BastionConnection
                project={project}
                scope={scope}
                request={request}
                value={bastion}
                onChange={(v) => {
                  reset();
                  setBastion(v);
                }}
              />
              <label htmlFor="direct-username">
                機器ユーザー名（今回だけ入力）
              </label>
              <TextInput
                id="direct-username"
                value={username}
                onChange={(_, v) => {
                  reset();
                  setUsername(v);
                }}
                autoComplete="off"
              />
              <label htmlFor="direct-port">SSH port</label>
              <TextInput
                id="direct-port"
                type="number"
                value={port}
                min={1}
                max={65535}
                onChange={(_, v) => {
                  reset();
                  setPort(v);
                }}
              />
              <label htmlFor="direct-password">
                機器パスワード（保存しません）
              </label>
              <TextInput
                id="direct-password"
                type="password"
                value={password}
                onChange={(_, v) => setPassword(v)}
                autoComplete="off"
              />
              <Checkbox
                id="direct-use-enable"
                label="enable secret を使用"
                isChecked={useEnable}
                onChange={(_, v) => {
                  reset();
                  setUseEnable(v);
                  setEnable("");
                }}
              />
              {useEnable && (
                <label>
                  enable secret
                  <TextInput
                    aria-label="enable secret"
                    type="password"
                    value={enable}
                    onChange={(_, v) => setEnable(v)}
                    autoComplete="off"
                  />
                </label>
              )}
              <p>
                登録済みの SSH
                ホスト鍵を照合します。未登録の場合は「収集・正常性確認」の SSH
                ホスト鍵確認から登録してください。
              </p>
              <Button
                isDisabled={!targets.length || !username.trim()}
                onClick={() => void prepare()}
              >
                入力・対象を確認
              </Button>
              <div>
                <Button
                  variant="link"
                  isDisabled={!targets.length || !username.trim()}
                  onClick={() => void prepare(true)}
                >
                  同等の CLI
                </Button>
              </div>
            </fieldset>
            {cli && <CliCode code={cli} label="同等の CLI" />}
            {preview && (
              <section aria-label="投入内容の最終確認">
                <Title headingLevel="h2">最終確認</Title>
                {!saveOnly && (
                  <p>
                    投入後保存：
                    {preview.automatic_save
                      ? "実施する（running config 全体）"
                      : "実施しない"}
                  </p>
                )}
                <table className="account-table">
                  <thead>
                    <tr>
                      <th>機器</th>
                      <th>送信行数</th>
                      <th>保護・送信予定</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.hosts.map((h: any) => (
                      <tr key={h.hostname}>
                        <td>{h.hostname}</td>
                        <td>{saveOnly ? 1 : h.count}</td>
                        <td>
                          {!saveOnly && (
                            <details>
                              <summary>送信予定と除外</summary>
                              <pre>{h.display_commands.join("\n")}</pre>
                              <pre>
                                {JSON.stringify(
                                  h.connection_protection,
                                  null,
                                  2,
                                )}
                              </pre>
                            </details>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <Checkbox
                  id="direct-ack"
                  isChecked={ack}
                  onChange={(_, v) => setAck(v)}
                  label={
                    saveOnly
                      ? "running config 全体が保存対象であることを確認しました"
                      : writeMemory
                        ? "対象・送信行と running config 全体の保存を確認しました。正常性確認・自動 rollback は行いません"
                        : "対象・保護設定・送信行を確認しました。失敗時に自動 rollback しません"
                  }
                />
                <label htmlFor="direct-confirm">
                  {saveOnly ? "SAVE" : "APPLY"} と入力
                </label>
                <TextInput
                  id="direct-confirm"
                  value={confirmed}
                  onChange={(_, v) => setConfirmed(v)}
                />
                {access !== "write" && (
                  <Alert
                    isInline
                    variant="warning"
                    title="ヘッダーの機器アクセスで変更予約を取得してください。"
                  />
                )}
                <Button
                  variant="danger"
                  isDisabled={
                    busy ||
                    access !== "write" ||
                    !ack ||
                    confirmed !== (saveOnly ? "SAVE" : "APPLY") ||
                    !password ||
                    (useEnable && !enable)
                  }
                  onClick={() => void execute()}
                >
                  {saveOnly ? "設定を保存" : "Config を投入"}
                </Button>
              </section>
            )}
            {job && <InlineJob ident={job.id} request={request} />}
          </>
        )}
      </CardBody>
    </Card>
  );
}
