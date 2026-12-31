import React, { useEffect, useRef, useState } from "react";
import { JobProgress } from "./JobProgress";
import { Button, Alert, Progress } from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { CliCode } from "./OfflineAnalysis";
import { ClabImagePreviewResult } from "./ClabImagePreview";
import { ClabImageInstallResult } from "./ClabImageInstall";
import { useProfile, effective } from "./LabCanvasImages";

type Request = (path: string, body?: object) => Promise<any>;
type Props = {
  data: any;
  request: Request;
  manage: Request;
  reload: () => void;
  invalidateCatalog: () => void;
  catalogStale: boolean;
  source: boolean;
  initialServer: string;
  goServers: () => void;
};
const allows = (v: any, id: string) =>
  v.allowed_projects.includes("*") || v.allowed_projects.includes(id);
const names: Record<string, string> = {
  MISSING: "未配置",
  PRESENT: "配置済み",
  BLOCKED_TAG_COLLISION: "TAG 競合",
  BLOCKED_PLATFORM: "非対応",
  UNCONFIRMED: "未確認",
};
export const normalize = (ref: string) => {
  const clean = ref.replace(/^(index\.)?docker\.io\//, "");
  return clean.includes("/") ? clean : "library/" + clean;
};
const refOf = (v: any) => v.repository + ":" + v.tag;
const key = () => crypto.randomUUID().replaceAll("-", "");
type Task = { name: string; id?: string; result?: any; state: string };

type Sample = {
  phase: string;
  bytes_done: number;
  bytes_total: number | null;
  updated_at: number;
  phase_seconds?: number;
};

const labels: Record<string, string> = {
  "admin/image-import-jobs": "Image を取得・登録",
  "admin/image-preview-jobs": "導入前確認",
  "admin/image-load-jobs": "Image を配布・導入",
  "admin/clab-setup-jobs": "実行サーバーを診断",
};
const phases: Record<string, string> = {
  probe: "取得元と TAG を照合中",
  save: "Docker から取得中",
  normalize: "配布用の形式に変換中",
  sync: "ディスクへの保存を確認中",
  verify: "ファイルの内容と SHA-256 を検査中",
  recheck: "取得元の Image ID を再照合中",
  register: "管理データに登録中",
  publish: "結果を保存中",
};

const mib = (v: number) =>
  (v / 1024 ** 2).toLocaleString("ja-JP", { maximumFractionDigits: 1 });

function ImageProgress({
  sample,
  waiting,
}: {
  sample: Sample;
  waiting: boolean;
}) {
  const [stalled, setStalled] = useState(false);
  useEffect(() => {
    setStalled(false);
    const timer = window.setTimeout(() => setStalled(true), 60000);
    return () => window.clearTimeout(timer);
  }, [sample.updated_at]);
  const {
    phase,
    bytes_done: done,
    bytes_total: total,
    phase_seconds: elapsed,
  } = sample;
  const measured = phase === "normalize" || phase === "verify";
  const percent =
    measured && total ? Math.min(100, Math.floor((100 * done) / total)) : null;
  const rate =
    !stalled &&
    !waiting &&
    elapsed &&
    elapsed >= 2 &&
    (measured || phase === "save")
      ? done / elapsed
      : 0;
  const seconds =
    measured && total && rate ? Math.ceil((total - done) / rate) : 0;
  return (
    <>
      {percent !== null && (
        <Progress
          title={
            phase === "normalize" ? "この Image の変換" : "この Image の検査"
          }
          value={percent}
          label={percent + "%"}
        />
      )}
      {done > 0 && (
        <p>
          {phase === "save"
            ? "取得済み"
            : phase === "sync"
              ? "保存サイズ"
              : "処理量"}
          　{mib(done)}
          {measured && total ? " / " + mib(total) : ""} MiB
          {rate > 0 && (
            <>
              　平均{" "}
              {rate < 0.05 * 1024 ** 2
                ? "0.1 MiB/s 未満"
                : mib(rate) + " MiB/s"}
            </>
          )}
          {seconds > 0 && (
            <>
              　この工程の残り約 {Math.floor(seconds / 60)} 分 {seconds % 60} 秒
            </>
          )}
        </p>
      )}
      {stalled && !waiting && (
        <Alert
          isInline
          variant="warning"
          title="進捗の更新が 60 秒以上ありません。"
        >
          Docker
          の応答やディスクへの書き込みを待っている場合があります。状態の照会を続けています。再実行は不要です。
        </Alert>
      )}
    </>
  );
}

function BatchStatus({
  rows,
  busy,
  started,
  ended,
  operation,
  sample,
  waiting,
}: {
  rows: Task[];
  busy: boolean;
  started: string;
  ended: string;
  operation: string;
  sample?: Sample;
  waiting: boolean;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (busy) panel.current?.scrollIntoView({ block: "nearest" });
  }, [started]);
  const done = rows.filter((v) => v.state === "完了").length;
  const current = rows.find(
    (v) => v.state === "受付中" || v.state === "処理中" || v.state === "要確認",
  );
  const failed = rows.some((v) => v.state === "要確認");
  const state = busy
    ? "running"
    : failed
      ? "failed"
      : done === rows.length
        ? "succeeded"
        : "cancelled";
  const title = busy
    ? current
      ? rows.indexOf(current) + 1 + " / " + rows.length + " 件目を処理中"
      : "準備中"
    : failed
      ? "要確認"
      : done === rows.length
        ? "完了"
        : "停止";
  const phase = waiting
    ? "管理データの混雑が解消するまで、状態の再取得を待っています。"
    : sample
      ? phases[sample.phase]
      : current?.state === "受付中"
        ? "受付中"
        : "実行状態を確認中";
  return (
    <div ref={panel}>
      <JobProgress
        job={{
          state,
          created_at: started,
          updated_at: ended,
          progress: busy ? sample : undefined,
        }}
        label={operation + "　" + title}
        operationPhase={phase}
      >
        {current && <strong>{current.name}</strong>}
        {busy && sample && <ImageProgress sample={sample} waiting={waiting} />}
        <Progress
          title="全体の進捗"
          value={(100 * done) / rows.length}
          label={"完了 " + done + " / " + rows.length + " 件"}
        />
        {busy && rows.length > 1 && (
          <p>
            この画面を開いたままお待ちください。画面を離れると次の Image
            の受付を停止します。
          </p>
        )}
      </JobProgress>
    </div>
  );
}

function useBatch(
  request: Request,
  manage: Request,
  reload: Props["reload"],
  invalidateCatalog: Props["invalidateCatalog"],
) {
  const closeStream = useRef<(() => void) | undefined>(undefined);
  const current = useRef({ request, manage });
  current.current = { request, manage };
  const live = useRef(true),
    stop = useRef(false);
  const [started, start] = useState(""),
    [ended, end] = useState(""),
    [operation, setOperation] = useState("");
  const [sample, update] = useState<Sample>(),
    [waiting, wait] = useState(false);
  const [stopping, setStopping] = useState<"after" | "cancel" | null>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [rows, setRows] = useState<Task[]>([]);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
      stop.current = true;
      closeStream.current?.();
    };
  }, []);
  function clear() {
    setRows([]);
    setError("");
  }
  // The audited stream only wakes the authorized GET. It never confirms a load.
  function waitForResult(id: string) {
    return new Promise<void>((resolve) => {
      const stream = new EventSource(
        `/api/v1/jobs/${encodeURIComponent(id)}/events`,
      );
      const finish = () => {
        window.clearTimeout(timer);
        stream.close();
        closeStream.current = undefined;
        resolve();
      };
      const timer = window.setTimeout(finish, 30000);
      closeStream.current = finish;
      stream.addEventListener("complete", finish);
      stream.addEventListener("stream-error", finish);
      stream.onerror = finish;
    });
  }
  // Only GETs may be retried. A POST may already have reached the worker.
  async function readJob(path: string, localImport: boolean) {
    const deadline = Date.now() + (localImport ? 15 * 60000 : 60000);
    let delay = 1000;
    while (live.current) {
      try {
        const value = await current.current.request(path);
        wait(false);
        return value;
      } catch (e: any) {
        if (
          e.status !== 503 ||
          e.code !== "WEBUI_STORAGE_UNAVAILABLE" ||
          e.retryAfter !== "1" ||
          Date.now() >= deadline
        )
          throw e;
        wait(true);
        await new Promise((resolve) => setTimeout(resolve, delay));
        delay = Math.min(5000, delay * 2);
      }
    }
  }
  async function run(
    path: string,
    entries: { name: string; body: any }[],
    accept: (reply: any) => boolean,
  ) {
    if (!entries.length || busy) return;
    const localImport = path === "admin/image-import-jobs";
    const list: Task[] = entries.map((e) => ({ name: e.name, state: "待機" }));
    const refresh = () => {
      if (live.current) setRows(list.map((v) => ({ ...v })));
    };
    stop.current = false;
    setStopping(null);
    wait(false);
    update(undefined);
    start(new Date().toISOString());
    setOperation(labels[path]);
    setBusy(true);
    setError("");
    refresh();
    try {
      for (const [i, entry] of entries.entries()) {
        if (!live.current || stop.current) return;
        update(undefined);
        const row = list[i];
        row.state = "受付中";
        refresh();
        const job = await current.current.manage(path, {
          ...entry.body,
          request_key: key(),
        });
        row.id = job.id;
        row.state = "処理中";
        refresh();
        while (live.current) {
          await new Promise((resolve) => setTimeout(resolve, 750));
          if (!live.current) return;
          if (!localImport) await waitForResult(job.id);
          if (!live.current) return;
          const progress = await readJob(
            "jobs/" + job.id + (localImport ? "?image_progress=true" : ""),
            localImport,
          );
          if (!live.current) return;
          update(progress.image_progress ?? undefined);
          if (
            ["queued", "running", "cancel_requested"].includes(progress.state)
          )
            continue;
          if (progress.state === "cancelled") {
            row.state = "取消済み";
            return;
          }
          if (progress.state !== "succeeded")
            throw Error(
              progress.error === "worker_exited_without_result"
                ? row.name +
                    " の処理が結果を記録する前に終了しました（worker_exited_without_result）。"
                : progress.error || "処理結果を実行履歴で確認してください。",
            );
          row.result = await readJob(
            "jobs/" + job.id + "/artifacts",
            localImport,
          );
          if (!live.current) return;
          if (!accept(row.result))
            throw Error(
              "条件を確認できないため停止しました。結果を確認してください。",
            );
          row.state = "完了";
          refresh();
          break;
        }
      }
      return list;
    } catch (e: any) {
      const failed = list.find((v) => v.state !== "完了");
      if (failed) failed.state = "要確認";
      if (live.current)
        setError(
          e.message +
            "　自動再送はしません。実行履歴と一覧を照合してください。" +
            (localImport
              ? "「保存済み一覧を更新」で登録済みの TAG を確認し、未登録分だけを選び直してください。"
              : ""),
        );
    } finally {
      for (const v of list) if (v.state === "待機") v.state = "未実行";
      refresh();
      if (localImport) {
        if (list.some((v) => v.state === "要確認" || v.state === "処理中"))
          invalidateCatalog();
        else reload();
      }
      if (live.current) {
        end(new Date().toISOString());
        setBusy(false);
        wait(false);
      }
    }
  }
  // Reattach only to the accepted job. Never advance to the remaining TAGs.
  async function inspectRegistration(row: Task) {
    if (!row.id || busy) return;
    const id = row.id;
    const patch = (data: Partial<Task>) =>
      setRows((prev) => prev.map((v) => (v.id === id ? { ...v, ...data } : v)));
    setBusy(true);
    setError("");
    update(undefined);
    patch({ state: "処理中" });
    try {
      while (live.current) {
        const status = await readJob(
          "jobs/" + id + "?image_progress=true",
          true,
        );
        if (!live.current) return;
        if (["queued", "running", "cancel_requested"].includes(status.state)) {
          update(status.image_progress);
          await new Promise((resolve) => setTimeout(resolve, 1500));
          continue;
        }
        if (status.state === "succeeded") {
          const result = await readJob("jobs/" + id + "/artifacts", true);
          if (!live.current) return;
          if (!result?.data?.inspection?.verified)
            throw Error(
              "登録結果を確認できません。保存済み一覧を更新してください。",
            );
          patch({ result, state: "完了" });
          reload();
        } else {
          patch({
            state: status.state === "cancelled" ? "取消済み" : "要確認",
          });
          setError(
            "処理は終了しています。保存済み一覧を更新し、未登録の TAG だけ選び直してください。" +
              (status.error || ""),
          );
        }
        return;
      }
    } catch (e: any) {
      if (live.current) {
        patch({ state: "要確認" });
        setError(e.message + "　登録は再送していません。");
      }
    } finally {
      if (live.current) {
        end(new Date().toISOString());
        setBusy(false);
        wait(false);
      }
    }
  }
  const running = rows.find((v) => v.state === "処理中");
  async function cancel(id: string) {
    stop.current = true;
    setStopping("cancel");
    try {
      await current.current.request("jobs/" + id + "/cancel", {
        reason: "利用者によるローカル Image 取得の中断",
      });
    } catch (e: any) {
      if (live.current) {
        setError(
          e.message +
            "　中断の結果を実行履歴で確認してください。後続の受付は停止しました。",
        );
        setStopping("after");
      }
    }
  }
  return {
    run,
    busy,
    clear,
    rows,
    output: (
      <>
        {error && <Alert variant="danger" isInline title={error} />}
        {rows.length > 0 && (
          <BatchStatus
            rows={rows}
            busy={busy}
            started={started}
            ended={ended}
            operation={operation}
            sample={sample}
            waiting={waiting}
          />
        )}
        {busy && (
          <div className="lab-actions">
            {rows.length > 1 && (
              <Button
                variant="secondary"
                isDisabled={!!stopping}
                onClick={() => {
                  stop.current = true;
                  setStopping("after");
                }}
              >
                {stopping ? "後続の受付を停止しました" : "処理中の 1 件で停止"}
              </Button>
            )}
            {operation === labels["admin/image-import-jobs"] && running?.id && (
              <Button
                variant="secondary"
                isDisabled={stopping === "cancel"}
                onClick={() => void cancel(running.id!)}
              >
                {stopping === "cancel" ? "中断を確認中" : "現在の取得も中断"}
              </Button>
            )}
            {stopping === "cancel" && (
              <p>
                書き込み中は中断まで時間がかかります。登録済みの Image
                は残ります。
              </p>
            )}
          </div>
        )}
        {rows.map((v) => (
          <div key={v.name}>
            <strong>
              {v.name}　{v.state}
            </strong>{" "}
            {v.id && <small>job {v.id}</small>}
            {v.id &&
              v.state === "要確認" &&
              operation === labels["admin/image-import-jobs"] && (
                <Button
                  variant="secondary"
                  isDisabled={busy}
                  onClick={() => inspectRegistration(v)}
                >
                  この Job の状態を再確認
                </Button>
              )}
            {v.result && (
              <details open={v.state === "要確認"}>
                <summary>結果と同等の CLI</summary>
                {v.result.kind === "clab-image-load-preview" ? (
                  <ClabImagePreviewResult value={v.result} />
                ) : v.result.kind === "clab-image-load" ? (
                  <ClabImageInstallResult value={v.result} />
                ) : (
                  <>
                    {v.result.data.id && (
                      <p>Archive SHA-256　{v.result.data.id}</p>
                    )}
                    <CliCode
                      label="ローカル取得の同等 CLI"
                      code={v.result.cli}
                    />
                  </>
                )}
              </details>
            )}
          </div>
        ))}
      </>
    ),
  };
}

export function ImageDistribution({
  data,
  request,
  manage,
  reload,
  invalidateCatalog,
  catalogStale,
  source,
  initialServer,
  goServers,
}: Props) {
  const [servers, setServers] = useState<any[]>([]),
    [status, setStatus] = useState<any[]>([]),
    [error, setError] = useState("");
  const [serial, setSerial] = useState(0),
    [serverId, setServer] = useState(initialServer),
    [project, setProject] = useState("");
  const [query, setQuery] = useState(""),
    [chosen, setChosen] = useState<string[]>([]),
    [sourceNote, setSourceNote] = useState("");
  const [inventory, setInventory] = useState<any>(null),
    [scanError, setScanError] = useState(""),
    [refresh, setRefresh] = useState(0);
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [ack, setAck] = useState(false);
  const [connection, connect] = useState<any>(null),
    [approved, approve] = useState<Task[]>([]);
  const batch = useBatch(request, manage, reload, invalidateCatalog);
  function choose(next: string[]) {
    setAck(false);
    setChosen(next);
  }
  function reset() {
    choose([]);
    approve([]);
    setAck(false);
    setPassword("");
    connect(null);
    batch.clear();
  }
  useEffect(() => {
    let active = true;
    setError("");
    setServers([]);
    setStatus([]);
    Promise.all([request("admin/clab-servers"), request("admin/image-status")])
      .then(([a, b]) => {
        if (!active) return;
        const rows = a.items.filter(
          (v: any) =>
            v.server.enabled && (!source || v.server.transport === "local"),
        );
        setServers(rows);
        setStatus(b.items);
        if (source && !rows.some((v: any) => v.server.id === serverId))
          setServer(rows[0]?.server.id || "");
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [serial, source]);
  const selected = servers.find((v) => v.server.id === serverId),
    server = selected?.server;
  const scanKey = source && server ? server.id + "/" + server.revision : "";
  const current = scanKey && inventory?.key === scanKey ? inventory : null;
  const fresh =
    current && current.refresh === refresh && current.serial === serial;
  const snapshot =
    current?.result ||
    (selected?.environment_confirmed ? selected.latest.result : null);
  useEffect(() => {
    if (!scanKey) return;
    let active = true;
    setScanError("");
    choose([]);
    request(
      "admin/local-image-list?" +
        new URLSearchParams({
          server: server.id,
          revision: String(server.revision),
        }),
    )
      .then((result) => {
        if (active) setInventory({ key: scanKey, refresh, serial, result });
      })
      .catch((e) => {
        if (active) setScanError(e.message);
      });
    return () => {
      active = false;
    };
  }, [scanKey, refresh, serial]);
  const ssh = server?.transport === "ssh";
  const projects = data.projects.filter(
    (p: any) => server && allows(server, p.id),
  );
  const catalog = data.items.filter((v: any) => !project || allows(v, project));
  const saved = (v: any) =>
    status.find(
      (s) =>
        s.id === v.server.id &&
        s.revision === v.server.revision &&
        s.observed_at === v.latest?.result?.completed_at,
    );
  const placement = (v: any, id: string) =>
    v.environment_confirmed
      ? saved(v)?.placements[id] || "UNCONFIRMED"
      : "UNCONFIRMED";
  const existing = new Map<string, any>(
    data.items.map((v: any) => [
      normalize(v.inspection.reference),
      v.inspection,
    ]),
  );
  const local = (snapshot?.images || []).map((v: any) => {
    const name = refOf(v),
      found = existing.get(name);
    return {
      name,
      id: name,
      image: v.image_id,
      label: catalogStale
        ? "登録状況を要確認"
        : found
          ? found.image_config_digest === v.image_id ||
            found.manifest_digest === v.image_id
            ? "登録済み"
            : "TAG 競合"
          : "未登録",
      ok: !!fresh && !catalogStale && !found,
    };
  });
  const rows: any[] = source
    ? local
    : catalog.map((v: any) => ({
        name: v.inspection.reference,
        id: v.id,
        image: v.inspection.image_config_digest,
        ok: !!selected && !!project && placement(selected, v.id) === "MISSING",
        item: v,
      }));
  const visible = rows.filter((v) =>
    v.name.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const picked = rows.filter((v) => v.ok && chosen.includes(v.id));
  const targets = servers.filter((v) => !project || allows(v.server, project));
  const locked = batch.busy || approved.length > 0;
  const auth =
    !!password &&
    !!reason.trim() &&
    (!ssh ||
      (connection?.route_id &&
        (connection.method === "stored-key" ||
          (connection.username && connection.password))));
  async function run() {
    const installing = approved.length > 0;
    const common = { current_password: password, reason };
    const remote = { ...common, bastion: ssh ? connection : null };
    const tasks = installing
      ? approved.map((v) => ({
          name: v.name,
          body: {
            ...remote,
            action: "load",
            source_job: v.id,
            confirmation: v.result.data.plan.confirmation,
            acknowledge_image_load: true,
          },
        }))
      : picked.map((v) => ({
          name: v.name,
          body: source
            ? {
                ...common,
                project_ids: [project],
                source_note: sourceNote,
                acknowledge_source: ack,
                server_id: server.id,
                server_revision: server.revision,
                reference: v.name,
                image_id: v.image,
                daemon_id: snapshot.daemon_id,
              }
            : {
                ...remote,
                project_id: project,
                server_id: server.id,
                server_revision: server.revision,
                artifact_id: v.id,
                artifact_revision: v.item.revision,
              },
        }));
    setPassword("");
    setAck(false);
    connect((v: any) =>
      v ? { ...v, password: "", key_passphrase: "" } : null,
    );
    approve([]);
    const results = await batch.run(
      source
        ? "admin/image-import-jobs"
        : installing
          ? "admin/image-load-jobs"
          : "admin/image-preview-jobs",
      tasks,
      (r) =>
        source
          ? r.data.inspection.verified
          : installing
            ? r.data.state === "IMAGE_PRESENT_VERIFIED" &&
              (!r.data.reply || r.data.reply.returncode === 0)
            : ["READY", "ALREADY_PRESENT"].includes(r.data.plan.state),
    );
    if (!source && !installing && results)
      approve(results.filter((v) => v.result.data.plan.state === "READY"));
    else choose([]);
  }
  return (
    <section
      className="image-distribution"
      aria-label={source ? "ローカル Docker から取得" : "配置状況と配布"}
    >
      <p>
        {source
          ? "ローカル Docker の一覧を自動取得します。取得時に Docker を再照合し、TAG ごとに検査して保管します。"
          : "保存済みの診断結果です。配布するサーバーと Project を選び、未配置の Image を確認してください。導入後は再診断してください。"}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <div className="lab-actions">
        <Button
          variant="secondary"
          isDisabled={locked}
          onClick={() => {
            reset();
            reload();
            setSerial(serial + 1);
          }}
        >
          保存済み一覧を更新
        </Button>
        <Button variant="link" isDisabled={batch.busy} onClick={goServers}>
          実行サーバーの診断へ
        </Button>
      </div>
      <fieldset disabled={locked}>
        <div className="composition-fields">
          <label>
            {source ? "取得元のローカルサーバー" : "配布先の実行サーバー"}
            <select
              value={serverId}
              onChange={(e) => {
                reset();
                setInventory(null);
                setServer(e.target.value);
                setProject("");
              }}
            >
              <option value="">選択してください</option>
              {servers.map((v) => (
                <option key={v.server.id} value={v.server.id}>
                  {v.server.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {source ? "登録先の Project" : "配布に使用する Project"}
            <select
              value={project}
              onChange={(e) => {
                reset();
                setProject(e.target.value);
              }}
            >
              <option value="">選択してください</option>
              {projects.map((p: any) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
              {source && server?.allowed_projects.includes("*") && (
                <option value="*">
                  すべての Project（今後作成するものを含む）
                </option>
              )}
            </select>
          </label>
          <label>
            Repository・TAG で絞り込み
            <input value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
        </div>
        {source && server && (
          <>
            <Button
              variant="secondary"
              isDisabled={locked || (!fresh && !scanError)}
              onClick={() => {
                reset();
                setScanError("");
                setRefresh(refresh + 1);
              }}
            >
              Docker の一覧を更新
            </Button>
            {scanError && (
              <Alert isInline variant="warning" title={scanError} />
            )}
            {!fresh && !scanError && (
              <p role="status">Docker の一覧を取得中…</p>
            )}
            {snapshot && (
              <p>
                {fresh ? "最新の取得" : "前回の一覧（参照のみ・選択不可）"}　
                {new Date(snapshot.completed_at).toLocaleString("ja-JP", {
                  timeZone: "Asia/Tokyo",
                })}
                （日本時間）
              </p>
            )}
          </>
        )}
        {source && !server && (
          <p>取得元のローカルサーバーを選択してください。</p>
        )}
        <div style={{ overflow: "auto", maxHeight: "26rem" }}>
          <table className="pf-v6-c-table pf-m-compact">
            <thead>
              <tr>
                <th>選択</th>
                <th>Repository / TAG</th>
                <th>Image ID</th>
                {source ? (
                  <th>登録状態</th>
                ) : (
                  targets.map((v) => (
                    <th key={v.server.id}>
                      {v.server.name}
                      <br />
                      <small>{saved(v)?.observed_at || "未確認"}</small>
                    </th>
                  ))
                )}
              </tr>
            </thead>
            <tbody>
              {visible.map((v) => (
                <tr key={v.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={"選択 " + v.name}
                      disabled={!v.ok}
                      checked={chosen.includes(v.id)}
                      onChange={(e) =>
                        choose(
                          e.target.checked
                            ? [...chosen, v.id]
                            : chosen.filter((id) => id !== v.id),
                        )
                      }
                    />
                  </td>
                  <td>{v.name}</td>
                  <td>
                    <details>
                      <summary>{v.image.slice(7, 19)}</summary>
                      {v.image}
                    </details>
                  </td>
                  {source ? (
                    <td>{v.label}</td>
                  ) : (
                    targets.map((t) => (
                      <td key={t.server.id}>{names[placement(t, v.id)]}</td>
                    ))
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!visible.length && <p>表示できる Image がありません。</p>}
        <p>
          選択 {picked.length} 件　{picked.map((v) => v.name).join("、")}
          {!source && picked.length > 0 && (
            <>
              　転送元の合計{" "}
              {(
                picked.reduce(
                  (total, v) => total + v.item.inspection.archive_bytes,
                  0,
                ) /
                1024 ** 2
              ).toFixed(1)}{" "}
              MiB
            </>
          )}
        </p>
        <Button
          variant="secondary"
          isDisabled={locked || !visible.some((v) => v.ok)}
          onClick={() =>
            choose([
              ...new Set([
                ...chosen,
                ...visible.filter((v) => v.ok).map((v) => v.id),
              ]),
            ])
          }
        >
          {source ? "表示中の未登録分を選択" : "表示中の未配置分を選択"}
        </Button>
        <Button variant="link" isDisabled={locked} onClick={() => choose([])}>
          選択を解除
        </Button>
        {source && (
          <label>
            由来と利用許諾の確認内容（任意）
            <input
              value={sourceNote}
              maxLength={1024}
              onChange={(e) => {
                setAck(false);
                setSourceNote(e.target.value);
              }}
            />
          </label>
        )}
      </fieldset>
      {new Set(picked.map((v) => normalize(v.name))).size !== picked.length && (
        <p role="alert">
          同じ TAG の登録が複数あります。配布する Image ID を 1
          つ選択してください。
        </p>
      )}
      {batch.output}
      {!!approved.length && (
        <>
          <p>
            配布先　{server?.name} ／ 配布対象　
            {approved.map((v) => v.name).join("、")}。確認は 5
            分間有効です。容量は 1
            件ずつ確認します。期限切れの場合は残りを再確認してください。
          </p>
          <Button
            variant="secondary"
            onClick={() => {
              approve([]);
              setAck(false);
              connect(null);
            }}
          >
            確認をやり直す
          </Button>
        </>
      )}
      {server && project && picked.length > 0 && (
        <>
          {ssh && (
            <BastionConnection
              key={server.id + project + approved.length}
              project={project}
              scope=""
              request={request}
              value={connection}
              onChange={connect}
              purpose="server"
              lockedRoute={approved[0]?.result?.data.ssh_server?.route_id}
              disabled={batch.busy}
              routesPath={
                "admin/clab-server-routes?server_id=" +
                server.id +
                "&project_id=" +
                project
              }
            />
          )}
          <fieldset disabled={batch.busy}>
            {(source || approved.length > 0) && (
              <label>
                <input
                  type="checkbox"
                  checked={ack}
                  onChange={(e) => setAck(e.target.checked)}
                />
                {source
                  ? "由来・利用許諾と公開先を確認しました"
                  : "対象と空き容量を確認し、このサーバーへの配布・導入を許可します"}
              </label>
            )}
            <label>
              操作理由
              <input
                value={reason}
                maxLength={500}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <label>
              管理者の再認証パスワード
              <input
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
          </fieldset>
          <Button
            isDisabled={
              batch.busy ||
              !auth ||
              (source ? !ack || !fresh : approved.length > 0 && !ack) ||
              new Set(picked.map((v) => normalize(v.name))).size !==
                picked.length
            }
            onClick={run}
          >
            {source
              ? "選択した Image を取得・登録"
              : approved.length
                ? "確認済みの Image を順次配布"
                : "不足 Image の導入前確認"}
          </Button>
        </>
      )}
    </section>
  );
}

export function findImage(ref: string, snapshot: any) {
  if (!ref || !snapshot?.image_inventory_complete) return;
  const [repo, digest] = normalize(ref).split("@");
  return snapshot?.images?.find((v: any) =>
    digest
      ? v.repository === repo && v.repo_digests.includes(digest)
      : refOf(v) === repo,
  );
}

export type ImageInputs = {
  request: Request;
  project: string;
  spec: any;
  baseline: any;
  nx: string;
  linux: string;
  kind: string;
};
export function useRequiredImages({
  request,
  project,
  spec,
  baseline,
  nx,
  linux,
  kind,
}: ImageInputs) {
  const {
    profile,
    targets,
    error: issue,
  } = useProfile(
    spec?.endpoints ?? baseline?.endpoint_inputs,
    (image_profile, nodes) =>
      request("projects/" + project + "/lab-image-profile", {
        image_profile,
        nodes,
      }),
  );
  const required = new Set<string>();
  if (nx) required.add(nx);
  for (const node of spec?.nodes || [])
    required.add(node.image || (node.kind === "arista_ceos" ? "" : nx));
  if (profile)
    for (const [name, type] of targets)
      required.add(
        effective(profile, name, type, {
          linux,
          "k8s-kind": kind,
        }).value,
      );
  return { required, profile, issue };
}

export function RequiredImages(props: ImageInputs) {
  const { request, project } = props;
  const { required, profile, issue } = useRequiredImages(props);
  const [servers, set] = useState<any[]>([]),
    [id, select] = useState(""),
    [error, fail] = useState("");
  const server = servers.find((v) => v.server.id === id);
  const snapshot = server?.environment_confirmed ? server.latest.result : null;
  async function check() {
    set([]);
    fail("");
    try {
      const data = await request("admin/clab-servers");
      const rows = data.items.filter(
        (v: any) => v.server.enabled && allows(v.server, project),
      );
      set(rows);
      if (!rows.length) fail("利用可能な実行サーバーがありません。");
    } catch (e: any) {
      fail(e.message);
    }
  }
  return (
    <details
      className="clab-advanced"
      onToggle={(e) => {
        if (e.currentTarget.open) void check();
      }}
    >
      <summary>必要な Image と実行先の配置を照合</summary>
      <p>
        保存済み診断との照合です。転送先は転送時に指定します。未配置の場合は「alred
        設定 → Container image 管理 → 実行サーバー別の配置状況」で配布できます。
      </p>
      <label>
        照合する実行サーバー
        <select value={id} onChange={(e) => select(e.target.value)}>
          <option value="">選択してください</option>
          {servers.map((v) => (
            <option key={v.server.id} value={v.server.id}>
              {v.server.name}
            </option>
          ))}
        </select>
      </label>
      <Button variant="link" onClick={check}>
        保存済み診断を更新
      </Button>
      {error && <p>{error}</p>}
      {snapshot && <p>取得日時　{snapshot.completed_at}</p>}
      {!profile && <p>{issue || "追加 Image を照合中…"}</p>}
      {[...required].map((ref) => {
        const match = findImage(ref, snapshot);
        return (
          <p key={ref}>
            {ref || "Image 未指定"}　
            {!snapshot || !ref
              ? "未確認"
              : match
                ? "配置あり ／ " + match.image_id
                : "未配置"}
          </p>
        );
      })}
    </details>
  );
}
