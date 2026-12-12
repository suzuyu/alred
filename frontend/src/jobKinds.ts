export const resultKinds = new Set([
  "clab-server-probe",
  "lab-project-plan",
  "lab-endpoint-generation",
  "route-diff",
  "health-snapshot",
  "saved-logging",
  "overlay-diagnostics",
  "evidence-create",
  "support-create",
  "direct-change",
  "evidence-import",
  "overlay-plan",
  "managed-change",
  "managed-health",
]);

export function hasPublishedResult(job: any): boolean {
  return (
    !job.data_expired &&
    (!job.restored_data_state ||
      ["available", "partial"].includes(job.restored_data_state)) &&
    !job.result?.purge &&
    (job.state === "succeeded" ||
      (job.state === "unknown" &&
        ((job.kind === "direct-change" &&
          job.result?.direct?.status === "PARTIAL") ||
          (job.kind === "managed-change" &&
            [
              "APPLY_FAILED",
              "DEVICE_STATE_UNKNOWN",
              "SAVE_FAILED",
              "ROLLBACK_FAILED",
            ].includes(job.result?.managed?.status))) &&
        !!job.result?.artifacts_sha256))
  );
}

export function restoredDataLabel(job: any): string | undefined {
  return (
    {
      available: "復元済み",
      partial: "一部の成果物はバックアップ未収録",
      not_in_backup: "成果物はバックアップ未収録",
      no_result: "復元時点で公開済み成果物なし",
      unmapped_root: "成果物の復元先を確認できません",
      unsupported_result: "この形式の成果物は復元未対応",
    } as Record<string, string>
  )[job.restored_data_state];
}

export function jobTitle(job: any): string {
  if (job.kind === "health-snapshot")
    return `${job.input_source === "device" ? "機器収集・正常性確認" : "外部ログ正常性確認"}（${job.purpose || "inspection"}）`;
  return (
    (
      {
        "clab-server-probe": "Containerlab 実行サーバーの環境確認",
        "lab-project-plan": "Lab Project の生成計画",
        "lab-endpoint-generation": "Lab サーバー・クラスタの世代生成",
        "route-diff": "経路比較",
        "support-create": "Support Bundle",
        "evidence-create": "Evidence Package",
        "overlay-diagnostics": "Overlay 診断",
        "saved-logging": "保存済み機器ログの確認",
        "collection-export": "保存済み Config・ログ ZIP",
        "inventory-export": "機器台帳 ZIP",
        "evidence-import": "Evidence Package のインポート",
        "overlay-plan": "Overlay 変更計画",
        "direct-change": "直接 Config 投入・保存",
        "managed-change": "承認済み Overlay の変更・保存",
        "managed-health": "Overlay 変更後の正常性確認",
      } as Record<string, string>
    )[job.kind] || job.kind
  );
}
