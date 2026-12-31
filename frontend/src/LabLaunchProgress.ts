// These are navigation hints only. The API owns eligibility and the underlying evidence.
export type LaunchProgress = {
  job_id: string;
  stage: "launch" | "observe" | "matched" | "expired";
  valid_seconds: number;
  deadline: number;
};
export type ResumeLaunch = { transfer: string; job: string; observe: boolean };
export type LaunchView = "manual" | "managed" | "reported";

export function launchView(job: string): LaunchView | null {
  try {
    const value = sessionStorage.getItem("alred:launch:" + job);
    return value === "manual" || value === "managed" || value === "reported" ? value : null;
  } catch {
    return null;
  }
}

export function rememberView(job: string, view: LaunchView) {
  try {
    sessionStorage.setItem("alred:launch:" + job, view);
  } catch {
    // The workflow also works without browser storage.
  }
}

export function withProgress(response: any, requestedAt: number) {
  return (response.placements ?? []).map((record: any) => {
    const progress = response.progress?.[record.id];
    return {
      ...record,
      progress: progress && { ...progress, deadline: requestedAt + progress.valid_seconds * 1000 },
    };
  });
}

export function resumePoint(record: { id: string; progress?: LaunchProgress }): ResumeLaunch | undefined {
  const check = record.progress;
  if (!check || check.stage === "expired") return;
  if (check.stage === "launch" && check.deadline <= performance.now()) return;
  return {
    transfer: record.id,
    job: check.job_id,
    observe: check.stage !== "launch" || launchView(check.job_id) === "reported",
  };
}
