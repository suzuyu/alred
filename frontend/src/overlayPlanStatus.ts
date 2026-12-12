export function overlayPlanStatus(value: any): string {
  if (!value) return "状態確認が必要";
  const labels: Record<string, string> = {
    rollback_closed: "切り戻し作業終了",
    completed: "作業完了",
    cancelled: "取り下げ済み",
    PLANNED: "作業前チェック待ち",
    plan_ready: "計画済み",
    approved: "承認済み",
    apply_running: "設定投入中",
    apply_completed: "設定投入済み・After 待ち",
    after_running: "After 確認中",
    after_completed: "After 確認済み・保存待ち",
    rollback_required: "切り戻し判断が必要",
    rollback_running: "切り戻し投入中",
    rolled_back: "切り戻し投入済み・検証待ち",
    rolled_back_and_verified: "切り戻し検証済み・終了待ち",
    rollback_health_failed: "切り戻し後確認に未解決事項あり",
    rollback_failed: "切り戻し失敗・要確認",
    device_state_unknown: "機器状態不明・要確認",
    plan_queued: "計画作成待ち",
    plan_running: "計画作成中",
    plan_failed: "計画作成失敗・要確認",
    plan_unknown: "計画作成結果不明",
    plan_cancelled: "計画作成取消",
    plan_cancel_requested: "計画作成の中断処理中",
    unavailable: "状態確認が必要",
  };
  return (
    (labels[value.state] || value.state) +
    (value.lifecycle === "completed_with_warnings" ? "（未解決事項あり）" : "")
  );
}
