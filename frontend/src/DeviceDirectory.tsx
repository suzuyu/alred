import { SavedConfigSearch } from "./SavedConfigSearch";
import { CollectionExport } from "./CollectionExport";
import { DeviceLog } from "./DeviceLog";
import { DeviceConfig } from "./DeviceConfig";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Tab,
  Tabs,
  TabTitleText,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Device = {
  hostname: string;
  ip: string;
  device_type: string;
  role: string;
  site: string;
  infrastructure: string;
  fabric_ids: string[];
};
type Fabric = { id: string; name?: string };
const missing = "未分類";
export function DeviceDirectory({
  rows,
  fabrics,
  generation,
  project,
  scope,
  get,
  change,
}: {
  rows: Device[];
  fabrics: Fabric[];
  generation: string | null;
  project: string;
  scope: string;
  get: (path: string) => Promise<any>;
  change?: (path: string, body: object) => Promise<any>;
}) {
  const [detailTab, setDetailTab] = useState<string | number>("basic");
  const [saved, setSaved] = useState<any>({});
  const [savedError, setSavedError] = useState("");
  const [savedRevision, setSavedRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [role, setRole] = useState("");
  const [site, setSite] = useState("");
  const [fabric, setFabric] = useState("");
  const [page, setPage] = useState(0);
  const detail = useRef<HTMLElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    setSelected(null);
    setPage(0);
  }, [rows, generation]);
  useEffect(() => {
    if (selected) detail.current?.focus();
  }, [selected]);
  const fabricName = (id: string) =>
    fabrics.find((f) => f.id === id)?.name || id;
  const filtered = rows.filter(
    (r) =>
      (!role || (r.role || missing) === role) &&
      (!site || (r.site || missing) === site) &&
      (!fabric || r.fabric_ids.includes(fabric)) &&
      [
        r.hostname,
        r.ip,
        r.role,
        r.site,
        r.infrastructure,
        ...r.fabric_ids.map(fabricName),
      ]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  const currentPage = Math.min(
    page,
    Math.max(0, Math.ceil(filtered.length / 50) - 1),
  );
  const pageHosts = filtered
    .slice(currentPage * 50, (currentPage + 1) * 50)
    .map((row) => row.hostname)
    .join(",");
  useEffect(() => {
    let active = true;
    setSaved({});
    setSavedError("");
    if (pageHosts)
      get(
        `projects/${encodeURIComponent(project)}/device-saved-status?scope_id=${encodeURIComponent(scope)}&hostnames=${encodeURIComponent(pageHosts)}`,
      )
        .then((data) => {
          if (active) setSaved(data.items);
        })
        .catch((e) => {
          if (active) setSavedError(e.message);
        });
    return () => {
      active = false;
    };
  }, [project, scope, pageHosts, generation, savedRevision]);
  const savedCell = (hostname: string, kind: "config" | "log") => {
    const value = saved[hostname];
    if (!value) return "確認中";
    if (value.error) return `確認できません：${value.error}`;
    const latest = value[kind]?.latest,
      attempt = value[kind]?.last_attempt;
    return (
      <>
        <div>
          {latest ? new Date(latest.collected_at).toLocaleString() : "未取得"}
        </div>
        {attempt && attempt.status !== "success" && (
          <div>
            最終試行：
            {(
              { failed: "失敗", cancelled: "中断", unknown: "不明" } as Record<
                string,
                string
              >
            )[attempt.status] || attempt.status}
            （{new Date(attempt.collected_at).toLocaleString()}）
          </div>
        )}
        {latest && (
          <Button
            variant="link"
            isInline
            aria-label={`${hostname} の${kind === "config" ? "最新 Config" : "最新収集ログ"}`}
            onClick={(event) => {
              returnFocus.current = event.currentTarget;
              setSelected(hostname);
              setDetailTab(kind === "config" ? "Config" : "収集ログ");
            }}
          >
            表示・取得
          </Button>
        )}
      </>
    );
  };
  const device = rows.find((r) => r.hostname === selected);
  const filter = (
    label: string,
    id: string,
    value: string,
    values: string[],
    change: (s: string) => void,
    name = (s: string) => s,
  ) => (
    <FormGroup label={label} fieldId={id}>
      <FormSelect
        id={id}
        value={value}
        onChange={(_, v) => {
          change(v);
          setPage(0);
        }}
      >
        <FormSelectOption value="" label="すべて" />
        {[...new Set(values)].sort().map((v) => (
          <FormSelectOption key={v} value={v} label={name(v)} />
        ))}
      </FormSelect>
    </FormGroup>
  );
  return (
    <section aria-label="機器一覧の基本情報" className="device-directory">
      <p>
        公開済み台帳の基本情報です。一覧・詳細の表示では機器へ接続しません。
      </p>
      <p className="device-directory-note">
        Config の表示・取得・Git 履歴は機器詳細から確認できます。
        収集ログも機器詳細から表示・取得できます。正常性確認の結果は「収集・正常性確認」または「実行履歴」から確認できます。
      </p>
      {change && (
        <details>
          <summary>保存済み Config を検索</summary>
          <SavedConfigSearch
            key={JSON.stringify([project, scope, generation])}
            project={project}
            scope={scope}
            request={change}
          />
        </details>
      )}
      <div className="health-check-filters">
        <FormGroup label="機器を検索" fieldId="device-directory-search">
          <TextInput
            id="device-directory-search"
            value={query}
            placeholder="機器名・管理 IP などの部分一致"
            onChange={(_, v) => {
              setQuery(v);
              setPage(0);
            }}
          />
        </FormGroup>
        {filter(
          "Role で絞り込み",
          "device-role",
          role,
          rows.map((r) => r.role || missing),
          setRole,
        )}
        {filter(
          "Site で絞り込み",
          "device-site",
          site,
          rows.map((r) => r.site || missing),
          setSite,
        )}
        {filter(
          "Fabric で絞り込み",
          "device-fabric",
          fabric,
          rows.flatMap((r) => r.fabric_ids),
          setFabric,
          fabricName,
        )}
        <Button
          variant="link"
          onClick={() => {
            setQuery("");
            setRole("");
            setSite("");
            setFabric("");
            setPage(0);
          }}
        >
          絞り込みを解除
        </Button>
      </div>
      <p role="status">
        表示対象 {filtered.length} / {rows.length} 台（選択範囲の公開台帳）
      </p>
      {change && (
        <CollectionExport
          project={project}
          scope={scope}
          hostnames={filtered.map((row) => row.hostname)}
          generation={generation}
          get={get}
          change={change}
        />
      )}
      <Button
        variant="link"
        onClick={() => setSavedRevision((value) => value + 1)}
      >
        保存状態を更新
      </Button>
      {savedError && (
        <Alert
          isInline
          variant="warning"
          title={`保存状態を取得できません：${savedError}`}
        />
      )}
      <p className="device-directory-note">
        取得日時は機器ごとに異なります。本文の整合性は表示・取得時に検証します。Git
        は Project の保存設定で選択した方式の記録を表示します。Config
        詳細の表示方式とは別です。
      </p>
      <div
        className="account-table-scroll"
        role="region"
        aria-label="公開済み機器台帳"
        tabIndex={0}
      >
        <table
          className="account-table iam-table"
          aria-label="機器一覧の基本情報"
        >
          <thead>
            <tr>
              <th>機器名</th>
              <th>管理 IP</th>
              <th>Site</th>
              <th>Fabric</th>
              <th>Role</th>
              <th>基盤</th>
              <th>接続方式</th>
              <th>最新成功 Config</th>
              <th>最新成功ログ</th>
              <th>Git 保存記録</th>
            </tr>
          </thead>
          <tbody>
            {filtered
              .slice(currentPage * 50, (currentPage + 1) * 50)
              .map((r) => (
                <tr key={r.hostname}>
                  <th scope="row">
                    <Button
                      variant="link"
                      isInline
                      onClick={(event) => {
                        returnFocus.current = event.currentTarget;
                        setSelected(r.hostname);
                      }}
                    >
                      {r.hostname}
                    </Button>
                  </th>
                  <td>{r.ip}</td>
                  <td>{r.site || missing}</td>
                  <td>{r.fabric_ids.map(fabricName).join(", ") || "未所属"}</td>
                  <td>{r.role || missing}</td>
                  <td>{r.infrastructure || missing}</td>
                  <td>{r.device_type}</td>
                  <td>{savedCell(r.hostname, "config")}</td>
                  <td>{savedCell(r.hostname, "log")}</td>
                  <td>
                    {saved[r.hostname]?.error
                      ? "確認できません"
                      : (
                          {
                            current: "最新 Config の保存記録あり",
                            stale: "最新 Config は未保存",
                            missing: saved[r.hostname]?.git_enabled
                              ? "保存記録なし"
                              : "自動 Git 保存は無効",
                          } as Record<string, string>
                        )[saved[r.hostname]?.git] || "確認中"}
                    {saved[r.hostname]?.git_mode &&
                      !saved[r.hostname]?.error && (
                        <small className="device-directory-git-mode">
                          {saved[r.hostname].git_mode === "verbatim"
                            ? "原文版"
                            : "秘密値除去版"}
                          {!saved[r.hostname].git_enabled &&
                          saved[r.hostname].git !== "missing"
                            ? "（自動保存は無効）"
                            : ""}
                        </small>
                      )}
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {!filtered.length && (
        <p>
          {rows.length
            ? "条件に一致する機器がありません。絞り込みを解除してください。"
            : "選択範囲の公開台帳に機器がありません。"}
        </p>
      )}
      <div className="account-toolbar">
        <Button
          variant="link"
          isDisabled={currentPage === 0}
          onClick={() => setPage(currentPage - 1)}
        >
          前の 50 件
        </Button>
        <span>
          {filtered.length ? currentPage * 50 + 1 : 0}〜
          {Math.min((currentPage + 1) * 50, filtered.length)} /{" "}
          {filtered.length} 件
        </span>
        <Button
          variant="link"
          isDisabled={(currentPage + 1) * 50 >= filtered.length}
          onClick={() => setPage(currentPage + 1)}
        >
          次の 50 件
        </Button>
      </div>
      {device && (
        <section
          className="device-directory-detail"
          ref={detail}
          tabIndex={-1}
          aria-label={`機器詳細: ${device.hostname}`}
        >
          <div className="account-toolbar">
            <Title headingLevel="h2">機器詳細: {device.hostname}</Title>
            <Button
              variant="link"
              onClick={() => {
                setSelected(null);
                returnFocus.current?.focus();
              }}
            >
              詳細を閉じる
            </Button>
          </div>
          <Tabs
            activeKey={detailTab}
            onSelect={(_, key) => setDetailTab(key)}
            tabListAriaLabel="機器詳細の表示"
          >
            <Tab eventKey="basic" title={<TabTitleText>基本情報</TabTitleText>}>
              <dl>
                {[
                  ["機器名", device.hostname],
                  ["管理 IP", device.ip],
                  ["Site", device.site || missing],
                  [
                    "Fabric",
                    device.fabric_ids.map(fabricName).join(", ") || "未所属",
                  ],
                  ["Role", device.role || missing],
                  ["基盤", device.infrastructure || missing],
                  ["接続方式", device.device_type],
                  ["台帳の公開版", generation || "未公開"],
                ].map(([label, value]) => (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
            </Tab>
            <Tab eventKey="Config" title={<TabTitleText>Config</TabTitleText>}>
              {detailTab === "Config" && (
                <DeviceConfig
                  key={device.hostname}
                  project={project}
                  scope={scope}
                  hostname={device.hostname}
                  generation={generation}
                  get={get}
                />
              )}
            </Tab>
            <Tab
              eventKey="収集ログ"
              title={<TabTitleText>収集ログ</TabTitleText>}
            >
              {detailTab === "収集ログ" && (
                <DeviceLog
                  key={device.hostname}
                  project={project}
                  scope={scope}
                  hostname={device.hostname}
                  generation={generation}
                  get={get}
                />
              )}
            </Tab>
            <Tab
              eventKey="実行履歴"
              isDisabled
              title={<TabTitleText>実行履歴（未対応）</TabTitleText>}
            />
          </Tabs>
        </section>
      )}
    </section>
  );
}
