import { useEffect, useState } from "react";

type Request = (path: string, body?: object) => Promise<any>;

/** Full snapshots tolerate missed updates; EventSource is never an executor. */
export function useJobState(
  ident: string,
  request: Request,
  suspended = false,
) {
  const [job, setJob] = useState<any>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [error, setError] = useState("");
  const [refreshGeneration, setRefreshGeneration] = useState(0);
  useEffect(() => {
    if (suspended) return;
    let active = true;
    let stream: EventSource | undefined;
    let timer: number | undefined;
    let finished = false;
    let generation = 0;
    const cleanupDeadline = Date.now() + 120000;
    const cleanupPending = (value: any) =>
      value.kind === "lab-transfer" && value.worker_stopped === false;
    function settle(value: any) {
      finished = terminal(value);
      if (!finished) return;
      stream?.close();
      if (cleanupPending(value) && Date.now() < cleanupDeadline)
        timer = window.setTimeout(connect, 2000);
    }
    const terminal = (value: any) =>
      ["succeeded", "failed", "cancelled", "unknown"].includes(value.state);
    setJob(null);
    setError("");
    async function connect() {
      stream?.close();
      window.clearTimeout(timer);
      const current = ++generation;
      try {
        const value = await request(`jobs/${ident}`);
        if (!active || current !== generation) return;
        setReconnecting(false);
        setJob(value);
        setError("");
        settle(value);
        if (finished) return;
        stream = new EventSource(
          `/api/v1/jobs/${encodeURIComponent(ident)}/events`,
        );
        stream.addEventListener("job", (event) => {
          if (!active || current !== generation) return;
          const latest = JSON.parse((event as MessageEvent).data);
          setJob(latest);
          setError("");
          settle(latest);
        });
        stream.addEventListener("complete", () => {
          if (!active || current !== generation) return;
          finished = true;
          stream?.close();
        });
        stream.addEventListener("stream-error", (event) => {
          if (!active || current !== generation) return;
          stream?.close();
          setJob(null);
          setError(JSON.parse((event as MessageEvent).data).message);
          timer = window.setTimeout(connect, 5000);
        });
        stream.onerror = () => {
          if (!active || finished || current !== generation) return;
          setReconnecting(true);
          // The stream periodically closes. REST revalidates the session and
          // obtains the latest snapshot; no stale response is shown on errors.
          stream?.close();
          timer = window.setTimeout(connect, 2000);
        };
      } catch (e) {
        if (!active || current !== generation) return;
        setJob(null);
        setError((e as Error).message);
        timer = window.setTimeout(connect, 5000);
      }
    }
    const refresh = () => {
      if (active && finished) void connect();
    };
    const visible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", visible);
    void connect();
    return () => {
      active = false;
      stream?.close();
      window.clearTimeout(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [ident, suspended, refreshGeneration]);
  return {
    reconnecting,
    job,
    setJob,
    error,
    setError,
    refresh: () => setRefreshGeneration((v) => v + 1),
  };
}
