import { OverlayHistoryPolicy } from "./OverlayHistoryPolicy";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  FormSelect,
  FormSelectOption,
  TextInput,
  Checkbox,
  Spinner,
} from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";
import { JobArtifacts } from "./JobArtifacts";

export function StorageManagement({
  request,
  change,
}: {
  request: (path: string) => Promise<any>;
  change: (path: string, body: object) => Promise<any>;
}) {
  const [overview, setOverview] = useState<any>(null),
    [data, setData] = useState<any>(null);
  const [root, setRoot] = useState(""),
    [policy, setPolicy] = useState<any>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<any>(null),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [confirm, setConfirm] = useState("");
  const [tab, setTab] = useState("operations");
  const [noticeKind, setNoticeKind] = useState<"info" | "warning">("info");
  async function load(id: string) {
    setBusy(true);
    setError("");
    setSelected(null);
    setPassword("");
    setData(null);
    try {
      setOverview(await request("admin/storage-retention"));
      if (id) {
        const v = await request("admin/storage-retention?root_id=" + id);
        setData(v);
        setPolicy(v.policy);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void load("");
  }, []);
  function choose(v: any) {
    setSelected(v);
    setPassword("");
    setConfirm("");
    setReason("");
    setNotice("");
  }
  async function execute() {
    setBusy(true);
    setError("");
    try {
      const v = await change("admin/storage-retention", {
        root_id: root,
        action: selected.action,
        change_id: selected.change_id || "",
        confirm_id: confirm,
        confirmation: selected.confirmation,
        policy: selected.action === "policy" ? policy : {},
        current_password: password,
        reason,
      });
      setNotice(v.message);
      setNoticeKind(
        v.status === "deferred" || v.audit_pending ? "warning" : "info",
      );
      await load(root);
    } catch (e) {
      setError((e as Error).message);
      setSelected(null);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  const bytes = (n: number) =>
    (n / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 1 }) +
    " MiB";
  const labels: Record<string, string> = {
    operations: "Operation 原本",
    archives: "圧縮 archive",
    collections: "Collections",
    config_git: "Config Git",
    download_zip: "取得用 ZIP",
    read_cache: "読取キャッシュ",
    web_management: "Web 管理データ",
    project_other: "その他",
  };
  return (
    <>
      <OverlayHistoryPolicy request={request} change={change} />
      <Card>
        <CardBody>
          <Title headingLevel="h1">保存データ管理</Title>
          <p>
            登録 Project
            の保存容量と保持設定を管理します。機器への接続は行いません。Collections
            の最新データ・Config Git・公開済み結果の参照は削除しません。
          </p>
          <div role="group" aria-label="整理対象">
            <Button
              variant={tab === "operations" ? "primary" : "secondary"}
              isDisabled={busy}
              onClick={() => setTab("operations")}
            >
              原本・archive
            </Button>{" "}
            <Button
              variant={tab === "zip" ? "primary" : "secondary"}
              isDisabled={busy}
              onClick={() => setTab("zip")}
            >
              ダウンロード用 ZIP
            </Button>
          </div>
          {busy && (
            <p role="status">
              <Spinner size="md" />{" "}
              保存領域を確認・処理しています。完了までお待ちください。
            </p>
          )}
          {error && <Alert isInline variant="danger" title={error} />}
          {notice && <Alert isInline variant={noticeKind} title={notice} />}
          {overview && (
            <details>
              <summary>全登録 Project の容量内訳</summary>
              {!overview.storage_usage.complete && (
                <Alert
                  isInline
                  variant="warning"
                  title="読み取れない領域があるため部分集計です。"
                />
              )}
              <table>
                <thead>
                  <tr>
                    <th>分類</th>
                    <th>ファイル容量</th>
                    <th>ディスク使用量</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(overview.storage_usage.categories).map(
                    ([k, v]: [string, any]) => (
                      <tr key={k}>
                        <td>{labels[k]}</td>
                        <td>{bytes(v.bytes)}</td>
                        <td>{bytes(v.allocated_bytes)}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
              <p>
                未登録の CLI
                保存先は含みません。読取キャッシュ・Collections・Config Git
                の削除操作は提供していません。
              </p>
            </details>
          )}
        </CardBody>
      </Card>
      {tab === "zip" ? (
        <JobArtifacts
          request={request}
          change={(body) => change("admin/job-artifacts/purge", body)}
        />
      ) : (
        <Card>
          <CardBody>
            <label htmlFor="retention-root">Project / Fabric / 保存領域</label>
            <FormSelect
              id="retention-root"
              value={root}
              isDisabled={busy}
              onChange={(_, v) => {
                setRoot(v);
                void load(v);
              }}
            >
              <FormSelectOption value="" label="保存領域を選択してください" />
              {overview?.roots.map((r: any) => (
                <FormSelectOption key={r.id} value={r.id} label={r.label} />
              ))}
            </FormSelect>
            {overview?.roots.length === 0 && (
              <p>
                Operation 保存領域がありません。収集済みの登録 Project
                が対象です。
              </p>
            )}
            <p>
              比較保存領域はそれぞれ別の保持単位です。設定は継承せず、選択した保存領域に適用します。
            </p>
            <Button
              variant="secondary"
              isDisabled={busy || !root}
              onClick={() => void load(root)}
            >
              容量・候補を再確認
            </Button>
            {data && (
              <>
                <details>
                  <summary>保持設定</summary>
                  <p>
                    自動整理は Web 起動中に 24
                    時間ごとに確認します。有効化すると次の確認から適用されます。停止中は実行しません。削除には保持日数と保持世代数の両方を満たす必要があります。
                  </p>
                  <Checkbox
                    id="auto-archive"
                    label="定期的に原本を圧縮する"
                    isChecked={policy.auto_archive}
                    isDisabled={busy || !!selected}
                    onChange={(_, v) =>
                      setPolicy({ ...policy, auto_archive: v })
                    }
                  />
                  <Checkbox
                    id="auto-delete"
                    label="定期的に保護対象外の archive を削除する（復旧不可）"
                    isChecked={policy.auto_delete}
                    isDisabled={busy || !!selected}
                    onChange={(_, v) =>
                      setPolicy({ ...policy, auto_delete: v })
                    }
                  />
                  {[
                    [
                      "archive_after_days",
                      "圧縮までの日数（Operation 終端から）",
                    ],
                    ["delete_after_days", "削除までの日数（archive 作成から）"],
                    ["keep_latest", "残す最新世代数（この保存領域単位）"],
                  ].map(([k, label]) => (
                    <div key={k}>
                      <label htmlFor={k}>{label}</label>
                      <TextInput
                        id={k}
                        type="number"
                        min={0}
                        max={3650}
                        value={String(policy[k])}
                        isDisabled={busy || !!selected}
                        onChange={(_, v) =>
                          setPolicy({
                            ...policy,
                            [k]: v === "" ? "" : Number(v),
                          })
                        }
                      />
                    </div>
                  ))}
                  <p>
                    設定ファイル：<code>{data.policy_path}</code>
                  </p>
                  <Button
                    isDisabled={
                      busy ||
                      [
                        "archive_after_days",
                        "delete_after_days",
                        "keep_latest",
                      ].some(
                        (k) =>
                          !Number.isInteger(policy[k]) ||
                          policy[k] < 0 ||
                          policy[k] > 3650,
                      )
                    }
                    onClick={() =>
                      choose({ action: "policy", confirmation: data.revision })
                    }
                  >
                    保持設定の保存を確認
                  </Button>
                </details>
                <details>
                  <summary>同等の CLI</summary>
                  <CliCode code={data.cli} label="保存データ管理の同等 CLI" />
                  <p>
                    上記は候補確認のみです。設定済みの自動整理ルールを一度実行する場合は{" "}
                    <code>--apply</code> を追加します。
                  </p>
                </details>
                {data.last_run.status && (
                  <p>
                    前回の整理状態：
                    {(
                      {
                        completed: "完了",
                        pending: "中断・要確認",
                        acknowledged: "保留解除済み",
                      } as Record<string, string>
                    )[data.last_run.status] || data.last_run.status}{" "}
                    / {data.last_run.change_id} / {data.last_run.action}
                  </p>
                )}
                {data.last_run.status === "pending" && (
                  <Alert
                    isInline
                    variant="warning"
                    title="前回の整理が中断されています。原本・archive・index を確認してください。"
                  >
                    <Button
                      variant="link"
                      isDisabled={busy}
                      onClick={() =>
                        choose({
                          action: "acknowledge",
                          confirmation: data.recovery_confirmation,
                        })
                      }
                    >
                      状態確認後に保留を解除
                    </Button>
                  </Alert>
                )}
                <p>
                  削除可能な archive：{bytes(data.deletable_bytes)}
                  。圧縮による削減量は実行後に確定します。比較待ちの before
                  は圧縮しません。
                </p>
                <div style={{ overflowX: "auto" }}>
                  <table style={{ minWidth: 850 }}>
                    <thead>
                      <tr>
                        <th>Operation ID</th>
                        <th>保存状態</th>
                        <th>原本／archive 容量</th>
                        <th>追加空き容量の目安</th>
                        <th>対象外の理由・操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.items.map((i: any) => (
                        <tr key={i.change_id}>
                          <td>
                            {i.change_id}
                            <br />
                            <small>{i.date}</small>
                          </td>
                          <td>
                            {i.location === "archived" ? "圧縮済み" : "原本"}
                          </td>
                          <td>{bytes(i.bytes)}</td>
                          <td>
                            {i.additional_bytes
                              ? bytes(i.additional_bytes)
                              : "—"}
                          </td>
                          <td>
                            {i.reason}
                            {i.status === "eligible" && (
                              <p>
                                <Button
                                  variant="secondary"
                                  isDisabled={busy}
                                  onClick={() => choose(i)}
                                >
                                  {i.action === "archive"
                                    ? "圧縮内容を確認"
                                    : "削除内容を確認"}
                                </Button>
                              </p>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {!data.items.length && (
                  <p>この保存領域に登録済み Operation はありません。</p>
                )}
                {selected && (
                  <section aria-label="整理の最終確認">
                    <Title headingLevel="h2">
                      {selected.action === "policy"
                        ? "保持設定を保存"
                        : selected.action === "archive"
                          ? "原本を圧縮"
                          : selected.action === "delete"
                            ? "archive を削除（復旧不可）"
                            : "保留状態を解除"}
                    </Title>
                    <p>
                      対象：
                      {overview.roots.find((r: any) => r.id === root)?.label} /{" "}
                      {selected.change_id}
                    </p>
                    {selected.change_id && (
                      <>
                        <label htmlFor="retention-confirm">
                          対象 Operation ID を再入力
                        </label>
                        <TextInput
                          id="retention-confirm"
                          value={confirm}
                          onChange={(_, v) => setConfirm(v)}
                          isDisabled={busy}
                        />
                      </>
                    )}
                    <label htmlFor="retention-reason">
                      保存データ管理の変更理由
                    </label>
                    <TextInput
                      id="retention-reason"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                      isDisabled={busy}
                    />
                    <label htmlFor="retention-password">
                      保存データ管理の再認証パスワード
                    </label>
                    <TextInput
                      id="retention-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                      isDisabled={busy}
                    />
                    <Button
                      variant={
                        selected.action === "delete" ? "danger" : "primary"
                      }
                      isDisabled={
                        busy ||
                        !password ||
                        !reason.trim() ||
                        (!!selected.change_id && confirm !== selected.change_id)
                      }
                      onClick={() => void execute()}
                    >
                      再認証して実行
                    </Button>{" "}
                    <Button
                      variant="link"
                      isDisabled={busy}
                      onClick={() => {
                        setSelected(null);
                        setPassword("");
                      }}
                    >
                      取消
                    </Button>
                  </section>
                )}
              </>
            )}
          </CardBody>
        </Card>
      )}
    </>
  );
}
