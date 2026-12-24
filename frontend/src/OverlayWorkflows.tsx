import { overlayPlanStatus } from "./overlayPlanStatus";
import { OverlayHistory } from "./OverlayHistory";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  Tabs,
  Tab,
  TabTitleText,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import { OfflineResult } from "./OfflineAnalysis";
import { OverlayWithdrawal } from "./OverlayWithdrawal";
import { openOverlayWork, workDate } from "./overlayWorkNavigation";

const approvalLabels: Record<string, string> = {
  unrequested: "未申請",
  requested: "承認待ち",
  rework: "差し戻し",
  approved: "承認済み",
  approval_invalid: "承認期限切れ・再確認",
  withdrawn: "取り下げ",
  closed: "作業終了",
  unavailable: "状態確認が必要",
};

export function OverlayWorkflows({
  focus,
  project,
  scope,
  request,
  mode = "plans",
}: {
  focus?: {id:string};
  mode?: "plans" | "approve" | "work";
  project: string;
  scope: string;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [tab, setTab] = useState<string | number>(
    mode === "work" ? "waiting" : "plans",
  );
  useEffect(() => {
    setTab(mode === "work" ? "waiting" : "plans");
  }, [mode]);
  const history = mode === "work" && tab !== "waiting";
  const listMode =
    mode === "work" ? "work" : tab === "pending" ? "approve" : "plans";
  const [status, setStatus] = useState("");
  const [value, setValue] = useState<any>(null),
    [selected, setSelected] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [tick, setTick] = useState(0);
  const [before, setBefore] = useState<number | null>(null);
  const [withdrawal, setWithdrawal] = useState("");
  const [releaseOnly, setReleaseOnly] = useState(false);
  useEffect(() => {
    setSelected("");
    setWithdrawal("");
    setStatus("");
    setBefore(null);
  }, [project, scope, tab, mode]);
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    if (!project || history) return;
    setBusy(true);
    void request(
      "overlay-requests?" +
        new URLSearchParams({
          project_id: project,
          scope_id: scope,
          mode: listMode,
          ...(before ? { before: String(before) } : {}),
        }),
    )
      .then((v) => {
        if (active) setValue(v);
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
  }, [project, scope, before, tick, listMode, history]);
  useEffect(() => {
    if (!focus) return;
    setWithdrawal("");
    setSelected(focus.id);
    requestAnimationFrame(() => document.getElementById("selected-approval")?.focus());
  }, [focus]);
  const items = (value?.items || []).filter(
    (item: any) => !status || item.approval_state === status,
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">
          {mode === "work" ? "作業・実績" : "計画・承認"}
        </Title>
        <p>
          {mode === "work"
            ? "承認済み計画の開始、作業の再開、終了後の結果・ログを確認します。"
            : "作成済みの計画を確認します。計画作成だけでは承認待ちになりません。未申請の計画を開き、承認を申請してください。"}
        </p>
        <Tabs
          activeKey={tab}
          onSelect={(_, key) => setTab(key)}
          aria-label={mode === "work" ? "作業一覧の区分" : "計画一覧の区分"}
        >
          {mode === "work"
            ? [
                <Tab
                  key="waiting"
                  eventKey="waiting"
                  title={<TabTitleText>作業待ち</TabTitleText>}
                />,
                <Tab
                  key="active"
                  eventKey="active"
                  title={<TabTitleText>作業中・要対応</TabTitleText>}
                />,
                <Tab
                  key="history"
                  eventKey="history"
                  title={<TabTitleText>作業実績</TabTitleText>}
                />,
              ]
            : [
                <Tab
                  key="plans"
                  eventKey="plans"
                  title={<TabTitleText>すべての計画</TabTitleText>}
                />,
                <Tab
                  key="pending"
                  eventKey="pending"
                  title={<TabTitleText>承認待ち</TabTitleText>}
                />,
              ]}
        </Tabs>
        {history ? (
          <OverlayHistory
            key={String(tab)}
            project={project}
            scope={scope}
            request={request}
            category={tab === "active" ? "active" : "closed"}
          />
        ) : (
          <>
            {!project && (
              <Alert
                isInline
                variant="info"
                title="Project を選択してください。"
              />
            )}
            {error && <Alert isInline variant="danger" title={error} />}
            <Button
              variant="secondary"
              isDisabled={busy || !project}
              onClick={() => {
                setBefore(null);
                setTick((t) => t + 1);
              }}
            >
              {mode === "work" ? "作業待ちを更新" : "計画一覧を更新"}
            </Button>
            {listMode === "plans" && (
              <FormSelect
                aria-label="承認状態で絞り込み"
                value={status}
                onChange={(_, v) => setStatus(v)}
              >
                <FormSelectOption value="" label="すべての承認状態" />
                {Object.entries(approvalLabels).map(([key, label]) => (
                  <FormSelectOption key={key} value={key} label={label} />
                ))}
              </FormSelect>
            )}
            {value && (
              <p>
                表が画面に収まらない場合は、左右にスクロールして操作列を確認できます。
              </p>
            )}
            {value && (
              <div className="account-table-scroll">
                <table
                  className="account-table"
                  style={{ minWidth: 1100 }}
                  aria-label="Overlay 計画一覧"
                >
                  <thead>
                    <tr>
                      <th>Change ID</th>
                      <th>設定対象</th>
                      <th>承認状態</th>
                      <th>現在の作業状態</th>
                      <th>計画作成時の検証区分</th>
                      <th>作成日時（JST+9）</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((item: any) => (
                      <tr key={item.id}>
                        <td>
                          {item.result?.overlay_plan?.change_id || "作成中"}
                        </td>
                        <td>{item.target_count} 台</td>
                        <td>
                          {
                            approvalLabels[
                              item.approval_state ||
                                (mode === "work" ? "approved" : "requested")
                            ]
                          }
                          {item.approval_state === "unavailable" &&
                            item.reason && <p>{item.reason}</p>}
                        </td>
                        <td>{overlayPlanStatus(item.overlay_work_status)}</td>
                        <td>
                          {item.result?.overlay_plan?.capability || "未取得"}
                        </td>
                        <td>{workDate(item.created_at)}</td>
                        <td>
                          <Button
                            variant="link"
                            isDisabled={item.state !== "succeeded"}
                            onClick={() => setSelected(item.id)}
                          >
                            計画・承認状態を確認
                          </Button>
                          {item.approval_state !== "withdrawn" && (
                            <Button
                              variant="link"
                              isDisabled={item.state !== "succeeded"}
                              onClick={() => openOverlayWork(item.id)}
                            >
                              作業を開く
                            </Button>
                          )}
                          {item.approval_state === "withdrawn" ? (
                            <>
                              <Button
                                variant="link"
                                onClick={() => {
                                  setSelected("");
                                  setReleaseOnly(true);
                                  setWithdrawal(item.id);
                                }}
                              >
                                予約を解放
                              </Button>
                              <Button
                                variant="link"
                                isDisabled={busy}
                                onClick={async () => {
                                  setBusy(true);
                                  setError("");
                                  try {
                                    const seed = await request(
                                      `jobs/${item.id}/overlay-replan`,
                                    );
                                    window.dispatchEvent(
                                      new CustomEvent("alred-overlay-replan", {
                                        detail: seed,
                                      }),
                                    );
                                  } catch (e) {
                                    setError((e as Error).message);
                                  } finally {
                                    setBusy(false);
                                  }
                                }}
                              >
                                予約を引き継いで再計画
                              </Button>
                            </>
                          ) : (
                            <Button
                              variant="link"
                              isDisabled={
                                item.state !== "succeeded" ||
                                [
                                  "rollback_closed",
                                  "completed",
                                  "cancelled",
                                  "unavailable",
                                ].includes(item.overlay_work_status?.state)
                              }
                              onClick={() => {
                                setSelected("");
                                setReleaseOnly(false);
                                setWithdrawal(item.id);
                              }}
                            >
                              取り下げ・予約解放
                            </Button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!items.length && (
                  <p>
                    {mode === "work"
                      ? "この範囲の作業待ちはありません。開始済みの作業は「作業中・要対応」を確認してください。"
                      : "この範囲の参照できる計画はありません。"}
                  </p>
                )}
              </div>
            )}
            {value?.next_before && (
              <Button
                isDisabled={busy}
                variant="secondary"
                onClick={() => setBefore(value.next_before)}
              >
                次の計画
              </Button>
            )}
            {selected && (
              <div id="selected-approval" tabIndex={-1}><OfflineResult
                key={selected}
                ident={selected}
                request={async (path, body) => {
                  const result = await request(path, body);
                  if (body !== undefined) setTick((t) => t + 1);
                  return result;
                }}
              /></div>
            )}
            {withdrawal && (
              <OverlayWithdrawal
                key={withdrawal + String(releaseOnly)}
                releaseOnly={releaseOnly}
                ident={withdrawal}
                request={request}
                onChanged={() => setTick((t) => t + 1)}
              />
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
