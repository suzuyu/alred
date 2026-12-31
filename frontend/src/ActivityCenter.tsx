import { WaitControls, Timing } from "./AiWait";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  NotificationBadge,
  NotificationDrawer,
  NotificationDrawerBody,
  NotificationDrawerHeader,
  NotificationDrawerList,
  NotificationDrawerListItem,
  Progress,
  Spinner,
  Tab,
  Tabs,
  TabTitleText,
} from "@patternfly/react-core";
import {
  CheckCircleIcon,
  ExclamationCircleIcon,
  ClockIcon,
  BanIcon,
  UserClockIcon,
} from "@patternfly/react-icons";
import { jobTitle } from "./jobKinds";
import "./activity.css";

export type Activity = {
  trial_pattern?: string;
  trial_passed?: boolean;
  id: string;
  version: string;
  target: "ai" | "job" | "approval";
  kind: string;
  state: string;
  updated: string;
  read: boolean;
  running: boolean;
  ended: boolean;
  temporary: boolean;
  progress: number | null;
  timing?: Timing;
  ai_scope: string | null;
  ai_expires: string | null;
};
type Snapshot = { items: Activity[]; unread: number; running: number };
const states: Record<string, string> = {
  queued: "待機中",
  running: "実行中",
  cancel_requested: "停止要求中",
  approval: "承認待ち",
  confirmation: "条件確認待ち",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "取消済み",
  unknown: "結果不明",
  interrupted: "中断",
  aborted: "中止",
};
const titles: Record<string, string> = {
  "ai-turn": "AI Chat",
  "backup-create": "バックアップ作成",
  "overlay-auto": "Overlay 自動実行",
  "lab-transfer": "Lab 転送",
  "health-snapshot": "収集・正常性確認",
  "network-test": "通信試験",
  "ai-agent": "AI Agent",
};
function status(row: Activity) {
  if (row.trial_passed === false) return <UserClockIcon />;
  if (row.state === "succeeded")
    return (
      <CheckCircleIcon color="var(--pf-t--global--color--status--success--default)" />
    );
  if (["approval", "confirmation"].includes(row.state))
    return <UserClockIcon />;
  if (row.state === "queued") return <ClockIcon />;
  if (row.running) return <Spinner size="sm" aria-label="処理中" />;
  if (row.state === "cancelled") return <BanIcon />;
  return (
    <ExclamationCircleIcon color="var(--pf-t--global--color--status--danger--default)" />
  );
}

export function ActivityCenter({
  project,
  scope,
  resolveScope,
  request,
  open,
  disabled,
}: {
  project: string;
  scope: string;
  resolveScope: (
    id: string,
  ) => { label: string; select: () => void } | undefined;
  request: (path: string, body?: object) => Promise<any>;
  open: (activity: Activity) => Promise<void>;
  disabled: boolean;
}) {
  const path = "activity?" + new URLSearchParams({ project });
  const [snapshot, set] = useState<Snapshot>();
  const [tab, select] = useState<string | number>("all");
  const [visible, show] = useState(false);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [issue, warn] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const live = useRef(false);
  const refresh = useRef(() => {});
  useEffect(() => {
    let active = true,
      reading = false,
      again = false,
      timer = 0,
      errors = 0;
    live.current = true;
    async function read() {
      clearTimeout(timer);
      if (!active || document.hidden) return;
      if (reading) {
        again = true;
        return;
      }
      reading = true;
      let delay = 15000;
      try {
        const result: Snapshot = await request(path);
        if (active) {
          set(result);
          fail("");
          errors = 0;
        }
        if (result.running || dialog.current?.open) delay = 3000;
      } catch {
        if (active) {
          set(undefined);
          fail(
            "通知を取得できません。接続を確認してください。自動で再接続します。",
          );
        }
        delay = Math.min(30000, 3000 * 2 ** Math.min(4, errors++));
      } finally {
        reading = false;
        if (active) timer = window.setTimeout(read, again ? 0 : delay);
        again = false;
      }
    }
    refresh.current = read;
    void read();
    window.addEventListener("online", read);
    window.addEventListener("alred-activity", read);
    document.addEventListener("visibilitychange", read);
    return () => {
      active = live.current = false;
      clearTimeout(timer);
      window.removeEventListener("online", read);
      window.removeEventListener("alred-activity", read);
      document.removeEventListener("visibilitychange", read);
    };
  }, [path]);
  const items = snapshot?.items ?? [];
  const waiting = items.filter((i) => i.state === "confirmation").length;
  const finishedAI = items.filter(
    (i) => i.target === "ai" && i.ended && !i.read,
  ).length;
  const shown = items.filter(
    (i) => tab === "all" || (tab === "running" ? i.running : i.ended),
  );
  const unread = items.filter((i) => !i.read);
  const ended = items.filter((i) => i.ended);
  function expand(t: string) {
    select(t);
    show(true);
    warn("");
    dialog.current?.showModal();
    refresh.current();
  }
  async function update(
    rows: Activity[],
    action: "read" | "clear",
    target?: Activity,
  ) {
    if (busy || disabled) return;
    wait(true);
    warn("");
    try {
      for (let i = 0; i < rows.length; i += 200) {
        await request(path, {
          action,
          versions: rows.slice(i, i + 200).map((r) => r.version),
        });
        if (!live.current) return;
      }
      if (target && live.current) {
        await open(target);
        dialog.current?.close();
      }
    } catch (e) {
      if (live.current) warn((e as Error).message);
    } finally {
      if (live.current) {
        wait(false);
        refresh.current();
      }
    }
  }
  const locked = busy || disabled;
  function destination(row: Activity) {
    const title =
      (titles[row.kind] ?? jobTitle(row)) + " ・ " + row.id.slice(0, 8);
    const origin = row.ai_scope ? resolveScope(row.ai_scope) : undefined;
    if (row.ai_scope && row.ai_scope !== scope) {
      return (
        <>
          <div>{title}</div>
          {origin ? (
            <Button
              isInline
              variant="link"
              isDisabled={locked}
              onClick={() => {
                if (
                  window.confirm(
                    `画面上部の範囲を「${origin.label}」に切り替えますか？ 未保存の入力が失われる場合があります。実行中の収集は継続します。`,
                  )
                )
                  origin.select();
              }}
            >
              開始時の範囲に戻す（{origin.label}）
            </Button>
          ) : (
            <small>
              開始時の範囲を選択できません。権限を確認してください。
            </small>
          )}
        </>
      );
    }
    return (
      <>
        <Button
          isInline
          variant="link"
          isDisabled={locked}
          onClick={() => update(row.read ? [] : [row], "read", row)}
        >
          {title}
        </Button>
        {origin && (
          <div>
            <small>{origin.label}</small>
          </div>
        )}
      </>
    );
  }
  return (
    <>
      {snapshot && snapshot.running > 0 && (
        <Button
          variant="plain"
          aria-label={`進行中 ${snapshot.running} 件を表示`}
          onClick={() => expand("running")}
        >
          <Spinner size="sm" aria-label="進行中" /> {snapshot.running}
        </Button>
      )}
      <NotificationBadge
        aria-label={
          error
            ? "通知の接続を確認"
            : `アクティビティ　未読 ${snapshot?.unread ?? 0} 件`
        }
        title="アクティビティと通知"
        variant={error ? "attention" : snapshot?.unread ? "unread" : "read"}
        count={snapshot?.unread || undefined}
        isExpanded={visible}
        onClick={() => expand("all")}
      />
      <dialog
        className="activity-center"
        ref={dialog}
        aria-label="アクティビティ"
        onClose={() => show(false)}
      >
        <NotificationDrawer>
          <NotificationDrawerHeader
            title="アクティビティ"
            customText={snapshot ? `未読 ${snapshot.unread} 件` : "状態未確認"}
            onClose={() => dialog.current?.close()}
            closeButtonAriaLabel="通知を閉じる"
          />
          <NotificationDrawerBody>
            <div className="activity-controls">
              <small>
                {project
                  ? "選択中の Project と一時処理を表示します。"
                  : "Project の通知を見るには画面上部で選択してください。"}
                終了は直近 100 件まで。クリアしても実行履歴は残ります。
              </small>
              <div>
                <Button
                  variant="link"
                  isDisabled={locked || !unread.length}
                  onClick={() => update(unread, "read")}
                >
                  すべて既読
                </Button>
                <Button
                  variant="link"
                  isDisabled={locked || !ended.length}
                  onClick={() => update(ended, "clear")}
                >
                  終了通知をクリア
                </Button>
                <Button variant="link" onClick={() => refresh.current()}>
                  更新
                </Button>
              </div>
              <Tabs
                aria-label="通知の絞り込み"
                activeKey={tab}
                onSelect={(_, v) => select(v)}
              >
                <Tab
                  eventKey="all"
                  title={<TabTitleText>すべて</TabTitleText>}
                />
                <Tab
                  eventKey="running"
                  title={<TabTitleText>進行中</TabTitleText>}
                />
                <Tab
                  eventKey="ended"
                  title={<TabTitleText>終了</TabTitleText>}
                />
              </Tabs>
              {error && <Alert isInline variant="warning" title={error} />}
              {issue && <Alert isInline variant="warning" title={issue} />}
              {tab === "running" && (finishedAI > 0 || waiting > 0) && (
                <Button variant="link" isInline onClick={() => select("all")}>
                  AI Chat の条件確認待ち {waiting} 件・未読の終了 {finishedAI}{" "}
                  件を「すべて」で確認
                </Button>
              )}
              {snapshot && !shown.length && <p>該当する通知はありません。</p>}
            </div>
            <NotificationDrawerList>
              {shown.map((row) => (
                <NotificationDrawerListItem
                  key={row.version}
                  isRead={row.read}
                  tabIndex={-1}
                  isHoverable={false}
                  readStateScreenReaderText={row.read ? "既読" : "未読"}
                  onKeyDown={(e) => e.stopPropagation()}
                  variant={
                    row.state === "failed" || row.trial_passed === false
                      ? "danger"
                      : row.state === "succeeded"
                        ? "success"
                        : ["approval", "confirmation"].includes(row.state)
                          ? "warning"
                          : "info"
                  }
                >
                  <div className="activity-row">
                    <div>
                      {status(row)}{" "}
                      <strong>{states[row.state] ?? "要確認"}</strong>　
                      {!row.read && (
                        <small className="activity-unread">未読</small>
                      )}
                    </div>
                    {destination(row)}
                    {!disabled && row.state === "running" && row.timing && (
                      <WaitControls
                        turn={row.id}
                        api={request}
                        timing={row.timing}
                      />
                    )}
                    <div>
                      <small>
                        {new Date(row.updated).toLocaleString("ja-JP")}
                        {row.ai_expires && (
                          <>
                            {" "}
                            ・ 一時会話の期限{" "}
                            {new Date(row.ai_expires).toLocaleString("ja-JP")}
                          </>
                        )}
                      </small>
                    </div>
                    {row.progress != null && (
                      <Progress title="収集コマンド" value={row.progress} />
                    )}
                    {!row.read && (
                      <Button
                        variant="link"
                        size="sm"
                        isDisabled={locked}
                        onClick={() => update([row], "read")}
                      >
                        既読にする
                      </Button>
                    )}
                    {row.ended && (
                      <Button
                        variant="link"
                        size="sm"
                        isDisabled={locked}
                        onClick={() => update([row], "clear")}
                      >
                        クリア
                      </Button>
                    )}
                  </div>
                </NotificationDrawerListItem>
              ))}
            </NotificationDrawerList>
          </NotificationDrawerBody>
        </NotificationDrawer>
      </dialog>
    </>
  );
}
