import { ManualHelp } from "./ManualHelp";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  Label,
  ProgressStep,
  ProgressStepper,
  Spinner,
  Tab,
  Tabs,
  TabTitleText,
  TextInput,
  Title,
} from "@patternfly/react-core";
import {
  CloudUploadAltIcon,
  DatabaseIcon,
  CheckCircleIcon,
} from "@patternfly/react-icons";
import { CliCode } from "./OfflineAnalysis";
import "./backup-recovery.css";

type Request = (path: string, body?: object) => Promise<any>;
type Summary = {
  profile: string;
  version?: string;
  schema: number;
  project_count: number;
  snapshot_at: number;
  files: number;
  logical_bytes: number;
  config_history: string;
  config_git: boolean;
  images: boolean;
  operations: boolean;
};
type Entry = {
  id: string;
  at: number;
  actor: string;
  kind: string;
  status: string;
  source?: "stored" | "upload";
  source_id?: string;
  restore_id?: string;
  summary?: Summary;
  expires?: number;
  verify_only?: boolean;
  message?: string;
  code?: string;
  seal?: string;
  config?: string;
  reason?: string;
  artifacts?: Record<string, number>;
  sessions?: number;
  interrupted?: number;
};
type Control = {
  items: Entry[];
  current_version: string;
  upload_limit: number;
  expansion_limit: number;
  lifetime: number;
  available: number;
  directory: string;
};
type Item = {
  plan_id: string;
  phase: string;
  blocker?: string;
  availability: string;
  error?: string;
  encrypted_bytes?: number;
  options?: { profile: string };
  snapshot_at?: number;
  planned_at?: number;
  product_version?: string;
  sha256?: string;
};
type Listing = { items: Item[]; total: number; offset: number };
type Props = {
  request: Request;
  manage: Request;
  onLocks: () => void;
  disabled: boolean;
  creation: React.ReactNode;
  settings: React.ReactNode;
  clear: () => void;
};
const names = [
  "バックアップ作成",
  "バックアップ一覧",
  "復元",
  "実行履歴",
  "環境管理",
  "設定",
];
const steps = ["復元元を選択", "検証結果", "隔離復元の結果", "起動許可の結果"];
const profiles: Record<string, string> = {
  management: "管理設定",
  "management-config": "管理設定・Config",
  "management-latest": "管理設定・最新 Config とログ",
  full: "全体",
};
const status: Record<string, string> = {
  running: "処理中",
  uploaded: "受信済み",
  verified: "検証済み",
  finished: "検証のみ完了",
  discarded: "破棄済み",
  consumed: "使用済み",
  expired: "期限切れ",
  prepared: "起動許可待ち",
  authorized: "起動許可済み",
  failed: "失敗",
  unknown: "要照合",
};
const actions: Record<string, string> = {
  upload: "アップロード",
  review: "検証",
  restore: "隔離復元",
  activate: "起動許可",
};
const reason: Record<string, string> = {
  lock: "実行ロックが残っています。稼働中・停止確認不能の場合は解除できません。停止確認済みのロックを解除した後は復旧確認も必要です。",
  hold: "復旧確認待ちです。対象の停止と成果物を確認し、保留を解除してください。",
  both: "実行ロックと復旧確認待ちがあります。稼働中の処理を停止せず、対象ごとに確認してください。",
};
const messages: Record<string, string> = {
  matched: "実体照合済み",
  missing: "ファイルがありません",
  changed: "ファイルが変更されています",
  invalid: "記録またはファイルが不正です",
  STARTED: "作成中・要確認",
  FAILED: "失敗",
  UNKNOWN: "結果不明",
  COMPLETED: "作成完了",
};
const stamp = (v?: number) =>
  v
    ? new Date(v * 1000).toLocaleString("ja-JP", { timeZone: "Asia/Tokyo" })
    : "記録なし";
const bytes = (v?: number) =>
  v === undefined
    ? "—"
    : v >= 1024 ** 3
      ? (v / 1024 ** 3).toLocaleString(undefined, {
          maximumFractionDigits: 2,
        }) + " GiB"
      : (v / 1024 ** 2).toLocaleString(undefined, {
          maximumFractionDigits: 2,
        }) + " MiB";
const base = "admin/backups";
function H({ children }: { children: React.ReactNode }) {
  return (
    <Title headingLevel="h2" size="xl">
      {children}
    </Title>
  );
}
function Panel({ children }: { children: React.ReactNode }) {
  return (
    <Card>
      <CardBody>
        <div className="bk-stack">{children}</div>
      </CardBody>
    </Card>
  );
}
function Facts({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <dl>
      {items.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}
export function BackupBlocker({
  blocker,
  onLocks,
}: {
  blocker: string;
  onLocks: () => void;
}) {
  return (
    <Alert
      isInline
      variant="warning"
      title="実行状態を確認して再見積もりしてください"
    >
      {reason[blocker]}
      <br />
      <Button variant="link" isInline onClick={onLocks}>
        実行・ロック管理を開く
      </Button>
    </Alert>
  );
}
function usable(v: Item) {
  return v.phase === "COMPLETED" && v.availability === "matched";
}
function ArchiveList({
  data,
  offset,
  change,
  query,
  search,
  pick,
  onLocks,
}: {
  data: Listing;
  offset: number;
  change: (n: number) => void;
  query: string;
  search: (v: string) => void;
  pick: (id: string, only: boolean) => void;
  onLocks: () => void;
}) {
  const [detail, open] = useState("");
  return (
    <Panel>
      <H>この環境のバックアップ</H>
      <p>
        現在の管理領域の作成記録です。取得・検証時にファイルのハッシュを再照合します。
      </p>
      <div className="bk-actions">
        <input
          type="search"
          aria-label="作成記録を検索"
          maxLength={128}
          placeholder="Plan ID・profile・状態"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
        <Button variant="secondary" onClick={() => pick("", false)}>
          アップロードから復元
        </Button>
      </div>
      <div className="bk-records">
        <div className="bk-line bk-heading">
          <span>作成日時（JST）</span>
          <span>対象／製品版</span>
          <span>容量</span>
          <span>状態</span>
          <span>操作</span>
        </div>
        {data.items.map((v) => (
          <section key={v.plan_id} aria-label={"Plan " + v.plan_id}>
            <div className="bk-line">
              <span>
                {stamp(v.snapshot_at || v.planned_at)}
                {!v.snapshot_at && "（見積時）"}
                <small>{v.plan_id.slice(0, 10)}…</small>
              </span>
              <span>
                {profiles[v.options?.profile || ""] || "—"}
                <small>{v.product_version || "版の記録なし"}</small>
              </span>
              <span>{bytes(v.encrypted_bytes)}</span>
              <Label color={usable(v) ? "green" : "orange"}>
                {messages[v.availability] || messages[v.phase]}
              </Label>
              <div className="bk-actions">
                <Button
                  variant="link"
                  isInline
                  onClick={() => open(detail === v.plan_id ? "" : v.plan_id)}
                >
                  詳細
                </Button>
                {usable(v) && (
                  <>
                    <Button
                      variant="link"
                      isInline
                      onClick={() => pick(v.plan_id, true)}
                    >
                      検証
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => pick(v.plan_id, false)}
                    >
                      復元
                    </Button>
                  </>
                )}
              </div>
            </div>
            {detail === v.plan_id && (
              <div className="bk-stack bk-detail">
                <Facts
                  items={[
                    ["Plan ID", v.plan_id],
                    ["SHA-256", v.sha256 || "—"],
                  ]}
                />
                {usable(v) ? (
                  <a href={"/api/v1/admin/backups/" + v.plan_id + "/download"}>
                    暗号化 archive をダウンロード
                  </a>
                ) : v.blocker ? (
                  <BackupBlocker blocker={v.blocker} onLocks={onLocks} />
                ) : (
                  <p>
                    {v.error || messages[v.availability] || messages[v.phase]}{" "}
                    ・ 保存先と実行状態を確認してください。
                  </p>
                )}
              </div>
            )}
          </section>
        ))}
        {data.items.length === 0 && <p>条件に一致する記録はありません。</p>}
      </div>
      <div className="bk-actions">
        <Button
          variant="secondary"
          isDisabled={!offset}
          onClick={() => change(Math.max(0, offset - 20))}
        >
          前へ
        </Button>
        {1 + offset / 20} ページ <span>全 {data.total} 件</span>
        <Button
          variant="secondary"
          isDisabled={offset + 20 >= data.total}
          onClick={() => change(offset + 20)}
        >
          次へ
        </Button>
      </div>
    </Panel>
  );
}

type Generation = { id: string; status: string; summary: Summary };
type Selection = {
  revision: number;
  current: string;
  previous: string | null;
  pending: string | null;
  outcome: string;
  isolated: boolean;
  candidates: Generation[];
};
const environmentPath = base + "/environments";
const generationName = (id: string) => (id === "original" ? "初期環境" : id);
function EnvironmentPanel({
  request,
  manage,
  selected,
  run,
  disabled,
}: {
  request: Request;
  manage: Request;
  selected: string;
  run: (title: string, fn: () => Promise<void>) => Promise<void>;
  disabled: boolean;
}) {
  const [data, setData] = useState<Selection>();
  const [choice, choose] = useState(selected);
  const [pwd, password] = useState(""),
    [reason, explain] = useState(""),
    [ok, agree] = useState(false);
  const [error, warn] = useState("");
  const api = useRef(request);
  api.current = request;
  useEffect(() => {
    let live = true;
    api
      .current(environmentPath)
      .then((v) => {
        if (live) setData(v);
      })
      .catch((e) => {
        if (live) warn(e.message);
      });
    return () => {
      live = false;
    };
  }, []);
  function select(id: string) {
    choose(id);
    password("");
    explain("");
    agree(false);
  }
  if (error) return <Alert isInline variant="danger" title={error} />;
  if (!data) return <Spinner size="md" />;
  if (data.isolated)
    return (
      <Panel>
        <Alert isInline variant="info" title="隔離先を直接起動しています">
          正式採用はこの WebUI
          を停止し、元の環境の「環境管理」で予約してください。
        </Alert>
      </Panel>
    );
  const candidate = data.candidates.find(
    (c) => c.id === choice && c.status === "authorized",
  );
  const action = data.pending
    ? "cancel"
    : choice === data.previous
      ? "rollback"
      : "adopt";
  const label =
    action === "cancel"
      ? "予約を取り消す"
      : action === "rollback"
        ? "切り戻しを予約"
        : "正式採用を予約";
  function apply() {
    if (!data) return;
    const revision = data.revision;
    void run("環境の状態を照合中", async () => {
      try {
        const response = await manage(environmentPath, {
          revision,
          target: choice,
          action,
          current_password: pwd,
          reason,
          confirmed: ok,
          request_key: crypto.randomUUID().replaceAll("-", ""),
        });
        setData(response);
      } finally {
        select("");
      }
    });
  }
  return (
    <div className="bk-grid">
      <Panel>
        <H>通常起動の環境</H>
        <Facts
          items={[
            ["現在の環境", generationName(data.current)],
            [
              "切り戻し先",
              data.previous ? generationName(data.previous) : "なし",
            ],
          ]}
        />
        {data.pending ? (
          <>
            <Alert isInline variant="warning" title="次回起動の切替を予約済み">
              切替先　{generationName(data.pending)}
              <br />
              作業を終えて WebUI
              を停止し、元と同じディレクトリ・起動設定で再起動してください。隔離先の設定ファイルの指定は不要です。
            </Alert>
            <CliCode
              label="通常起動例（開発環境・既定設定）"
              code="uv run python alred.py webui"
            />
            <Button variant="secondary" onClick={() => select(data.pending!)}>
              予約の取消を確認
            </Button>
          </>
        ) : (
          <>
            {data.outcome === "interrupted" && (
              <Alert isInline variant="danger" title="切替が完了しませんでした">
                前の環境を維持しています。起動ログと復元先を確認してください。
              </Alert>
            )}
            {data.outcome === "cancelled" && (
              <Alert isInline variant="info" title="予約を取り消しました" />
            )}
            {["adopted", "reverted"].includes(data.outcome) && (
              <Alert
                isInline
                variant="success"
                title={
                  data.outcome === "adopted"
                    ? "復元環境を使用中"
                    : "前の環境に切り戻しました"
                }
              >
                Project、権限と外部接続設定を確認してください。
              </Alert>
            )}
            {data.previous && (
              <Button
                variant="secondary"
                onClick={() => select(data.previous!)}
              >
                切り戻しを確認
              </Button>
            )}
            <H>この環境で復元した候補</H>
            {!data.candidates.length && (
              <p>
                候補はありません。「復元」で隔離復元と起動許可を済ませると、ここで選べます。
              </p>
            )}
            {data.candidates.map(({ id, status, summary: s }) => (
              <section className="bk-history bk-stack" key={id}>
                <strong>
                  {stamp(s.snapshot_at)} ・ {profiles[s.profile]} ・{" "}
                  {s.project_count} Project
                </strong>
                <small>復元 ID　{id}</small>
                <small>
                  作成元　{s.version || "版の記録なし"} ・ DB 形式 {s.schema}
                </small>
                {status === "authorized" ? (
                  <Button
                    variant="secondary"
                    isDisabled={id === choice}
                    onClick={() => select(id)}
                  >
                    正式採用を確認
                  </Button>
                ) : (
                  <p>
                    {status === "prepared"
                      ? "復元した管理者が実行履歴から起動を許可してください。"
                      : "起動許可を確認できません。実行履歴を確認してください。"}
                  </p>
                )}
              </section>
            ))}
          </>
        )}
      </Panel>
      <Panel>
        {choice && (candidate || action !== "adopt") ? (
          <>
            <H>{label}</H>
            <strong>対象　{generationName(choice)}</strong>
            {action !== "cancel" && (
              <>
                <Alert
                  isInline
                  variant="warning"
                  title="全 Project と管理者を含む権限が切り替わります"
                >
                  切替先のアカウントでログインします。現在のデータはそのまま残ります。両環境の変更は統合されません。
                  {action === "rollback" &&
                    "切り戻し先の外部接続設定も戻ります。接続先と二重管理の有無を確認してください。"}
                </Alert>
                {candidate && (
                  <Facts
                    items={[
                      ["対象", profiles[candidate.summary.profile]],
                      [
                        "Config 履歴",
                        candidate.summary.config_history === "all"
                          ? "全件"
                          : "最新のみ",
                      ],
                      [
                        "収録対象外",
                        [
                          !candidate.summary.operations && "作業履歴",
                          !candidate.summary.images && "イメージ",
                          !candidate.summary.config_git && "Config Git",
                        ]
                          .filter(Boolean)
                          .join("、") || "追加対象の除外なし",
                      ],
                    ]}
                  />
                )}
                <p>
                  隔離先を停止し、未完了の Job
                  がないことと切替先のログイン手段を確認してください。
                </p>
              </>
            )}
            <FormGroup label="現在の管理者パスワード" fieldId="env-password">
              <TextInput
                type="password"
                id="env-password"
                autoComplete="current-password"
                value={pwd}
                onChange={(_, v) => password(v)}
              />
            </FormGroup>
            <FormGroup label="操作理由" fieldId="env-reason">
              <TextInput
                id="env-reason"
                maxLength={500}
                value={reason}
                onChange={(_, v) => explain(v)}
              />
            </FormGroup>
            <Checkbox
              id="env-consent"
              label="対象と影響を確認しました"
              isChecked={ok}
              onChange={(_, v) => agree(v)}
            />
            <Button
              isDisabled={disabled || !pwd || !reason.trim() || !ok}
              onClick={apply}
            >
              再認証して{label}
            </Button>
            <Button variant="link" isInline onClick={() => select("")}>
              確認を閉じる
            </Button>
          </>
        ) : (
          <>
            <H>切替の流れ</H>
            <p>
              1.
              復元元の管理者でログインできることを確認し、隔離先を停止します。
            </p>
            <p>2. 正式採用を予約し、通常の WebUI を手動で再起動します。</p>
            <p>
              3.
              再ログイン後に登録内容を確認します。切り戻しにも予約と再起動が必要です。
            </p>
            <Alert
              isInline
              variant="info"
              title="復元領域は削除・移動しないでください"
            >
              元の管理データと復元先の両方を保持します。別途バックアップを保管してください。
            </Alert>
          </>
        )}
      </Panel>
    </div>
  );
}

export function BackupRecovery({
  request,
  manage,
  onLocks,
  disabled,
  creation,
  settings,
  clear,
}: Props) {
  const api = useRef(request);
  api.current = request;
  const [adopt, setAdopt] = useState(false),
    [target, setTarget] = useState("");
  const [tab, setTab] = useState(0),
    [busy, wait] = useState(""),
    [error, warn] = useState("");
  const [control, update] = useState<Control>(),
    [listing, list] = useState<Listing>({ items: [], offset: 0, total: 0 });
  const [offset, page] = useState(0),
    [query, setQuery] = useState("");
  const [stored, choose] = useState(false),
    [ident, select] = useState(""),
    [only, verifyOnly] = useState(false),
    [file, setFile] = useState<File>();
  const [checked, setChecked] = useState<Entry>(),
    [restored, setRestored] = useState<Entry>();
  const [secret, pass] = useState(""),
    [pwd, password] = useState(""),
    [why, explain] = useState(""),
    [ok, agree] = useState(false);
  const [refresh, reload] = useState(0);
  const [narrow, resize] = useState(window.innerWidth < 720);
  const panel = useRef<HTMLDivElement>(null);
  const step = restored
    ? restored.status === "authorized"
      ? 3
      : 2
    : checked
      ? 1
      : 0;
  const summary = checked?.summary || restored?.summary;
  useEffect(() => {
    const handler = () => resize(window.innerWidth < 720);
    window.addEventListener("resize", handler);
    return () => window.removeEventListener("resize", handler);
  }, []);
  useEffect(() => {
    if (tab === 0 || tab === 4) return;
    let live = true;
    async function load() {
      try {
        if (tab === 1 || tab === 2) {
          const v = await api.current(
            base +
              "?inspect=true&limit=20&offset=" +
              offset +
              "&query=" +
              encodeURIComponent(query),
          );
          if (live) list(v);
        }
        if (tab !== 1) {
          const v = await api.current(base + "/restorations");
          if (live) update(v);
        }
      } catch (e: any) {
        if (live) warn(e.message);
      }
    }
    void load();
    return () => {
      live = false;
    };
  }, [tab, offset, query, refresh]);
  function clean() {
    pass("");
    password("");
    explain("");
    agree(false);
  }
  function reset(server = false, id = "", verify = false) {
    clean();
    setAdopt(false);
    setTarget("");
    warn("");
    choose(server);
    select(id);
    verifyOnly(verify);
    setFile(undefined);
    setChecked(undefined);
    setRestored(undefined);
  }
  function go(next: number) {
    clear();
    reset();
    setTab(next);
    page(0);
    setQuery("");
    reload((n) => n + 1);
  }
  function search(value: string) {
    setQuery(value);
    page(0);
  }
  function pick(id: string, verify: boolean) {
    go(2);
    reset(Boolean(id), id, verify);
  }
  function selectFile(files: File[]) {
    reset(false, "", only);
    const f = files?.[0];
    if (
      !f ||
      files?.length !== 1 ||
      !f.name.endsWith(".tar.gz.zip") ||
      !f.size
    ) {
      warn("空でない .tar.gz.zip を 1 件選んでください。");
      return;
    }
    if (control && f.size > control.upload_limit) {
      warn("Web の上限を超えています。CLI を使用してください。");
      return;
    }
    setFile(f);
  }
  async function run(title: string, fn: () => Promise<void>) {
    if (busy) return;
    warn("");
    wait(title);
    try {
      await fn();
    } catch (e: any) {
      warn(
        e.message +
          (tab === 4
            ? "　結果が不明な場合は再ログインし、環境管理で予約を確認してください。"
            : "　処理の結果が不明な場合は実行履歴を確認してください。"),
      );
    } finally {
      clean();
      wait("");
      panel.current?.scrollIntoView({ block: "start" });
    }
  }
  async function verify() {
    await run("暗号化ファイルを検証中", async () => {
      let id = ident;
      if (!stored && file) {
        const upload: Entry = await api.current(base + "/uploads", file);
        if (upload.status !== "uploaded")
          throw Error(upload.message || "アップロード失敗");
        id = upload.id;
        select(id);
        setFile(undefined);
      }
      const v: Entry = await api.current(base + "/reviews", {
        source: stored ? "stored" : "upload",
        source_id: id,
        passphrase: secret,
        verify_only: only,
      });
      if (!["verified", "finished"].includes(v.status)) throw Error(v.message);
      setChecked(v);
    });
  }
  function pending() {
    if (restored) return "";
    return checked?.status === "verified"
      ? checked.id
      : !checked && !stored
        ? ident
        : "";
  }
  function leave(next: () => void) {
    const id = pending();
    if (!id) {
      next();
      return;
    }
    void run("検証を終了中", async () => {
      await api.current(base + "/reviews/" + id + "/discard", {});
      next();
    });
  }
  function discard(end: boolean) {
    leave(() => (end ? go(3) : reset(false, "", only)));
  }
  function transition() {
    const prepare = !restored;
    void run(prepare ? "隔離先へ復元中" : "起動条件を再検証中", async () => {
      const v: Entry = await manage(
        base +
          "/restorations" +
          (prepare ? "" : "/" + restored!.id + "/activate"),
        {
          current_password: pwd,
          reason: why,
          confirmed: ok,
          request_key: crypto.randomUUID().replaceAll("-", ""),
          ...(prepare
            ? { review_id: checked!.id, passphrase: secret }
            : { seal: restored!.seal }),
        },
      );
      if (v.status === "prepared") {
        setRestored(v);
        setChecked(undefined);
      } else if (v.status === "authorized") {
        setRestored({ ...restored!, status: v.status, config: v.config });
      } else {
        reset();
        throw Error([v.code, v.message].filter(Boolean).join(" ・ "));
      }
    });
  }
  async function resume(id: string) {
    await run("状態を照合中", async () => {
      const v: Entry = await api.current(base + "/restorations/" + id);
      if (!["prepared", "authorized"].includes(v.status))
        throw Error("状態が変更されています。");
      go(2);
      reset(v.source === "stored", v.source_id);
      setRestored(v);
    });
  }
  const enabled = secret.length >= 24 && secret.length <= 128;
  const selected = file?.name || ident;
  const passField = (
    <FormGroup
      label="バックアップ専用パスフレーズ（24～128 文字）"
      fieldId="restore-pass"
    >
      <TextInput
        type="password"
        id="restore-pass"
        autoComplete="new-password"
        value={secret}
        onChange={(_, v) => pass(v)}
      />
    </FormGroup>
  );
  const auth = (
    <>
      <FormGroup label="現在の管理者パスワード" fieldId="restore-admin">
        <TextInput
          type="password"
          autoComplete="current-password"
          id="restore-admin"
          value={pwd}
          onChange={(_, v) => password(v)}
        />
      </FormGroup>
      <FormGroup label="操作理由" fieldId="restore-reason">
        <TextInput
          id="restore-reason"
          maxLength={500}
          value={why}
          onChange={(_, v) => explain(v)}
        />
      </FormGroup>
      <Checkbox
        id="restore-consent"
        label="対象と影響を確認しました"
        isChecked={ok}
        onChange={(_, v) => agree(v)}
      />
      <Button
        isDisabled={
          !pwd || !why.trim() || !ok || (!restored && !enabled) || !!busy
        }
        onClick={transition}
      >
        {restored ? "再認証して起動を許可" : "再認証して隔離復元"}
      </Button>
    </>
  );
  const forms = [
    creation,
    <ArchiveList
      key="archive"
      data={listing}
      offset={offset}
      change={page}
      query={query}
      search={search}
      pick={pick}
      onLocks={onLocks}
    />,
    <div key="restore" className="bk-grid">
      <Panel>
        {narrow ? (
          <strong>
            {step + 1} / 4　{steps[step]}
          </strong>
        ) : (
          <ProgressStepper aria-label="復元手順">
            {steps.map((name, i) => (
              <ProgressStep
                key={name}
                titleId={"restore-step" + i}
                variant={
                  step === 3 || i < step
                    ? "success"
                    : i === step
                      ? "info"
                      : "pending"
                }
                isCurrent={step === i}
              >
                {name}
              </ProgressStep>
            ))}
          </ProgressStepper>
        )}
        {step === 0 && (
          <>
            <H>{only ? "バックアップを検証" : "バックアップを指定"}</H>
            <div className="bk-choices">
              {[false, true].map((server) => (
                <label
                  key={String(server)}
                  className={stored === server ? "bk-selected" : ""}
                >
                  <input
                    type="radio"
                    name="restore-source"
                    checked={stored === server}
                    onChange={() => leave(() => reset(server, "", only))}
                  />
                  <span>
                    <strong>
                      {server ? "保管済みから選択" : "ファイルをアップロード"}
                    </strong>
                    <small>
                      {server ? "この環境の作成記録" : "別の環境や手元のコピー"}
                    </small>
                  </span>
                </label>
              ))}
            </div>
            {stored ? (
              <>
                <label>
                  作成記録
                  <select
                    value={ident}
                    onChange={(e) => reset(true, e.target.value, only)}
                  >
                    <option value="">ファイルを選択</option>
                    {ident &&
                      !listing.items.some((v) => v.plan_id === ident) && (
                        <option value={ident}>{ident}</option>
                      )}
                    {listing.items.filter(usable).map((v) => (
                      <option key={v.plan_id} value={v.plan_id}>
                        {stamp(v.snapshot_at)} ・ {v.options?.profile} ・{" "}
                        {v.plan_id.slice(0, 10)}
                      </option>
                    ))}
                  </select>
                </label>
                <Button variant="link" isInline onClick={() => go(1)}>
                  一覧から検索
                </Button>
              </>
            ) : (
              <div
                className="bk-drop"
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  if (!busy) {
                    const files = Array.from(e.dataTransfer.files);
                    leave(() => selectFile(files));
                  }
                }}
              >
                <CloudUploadAltIcon />
                <strong>{selected || "暗号化ファイルをここにドロップ"}</strong>
                <small>
                  .tar.gz.zip ・ 1 件、最大 {bytes(control?.upload_limit)}
                </small>
                <Button
                  variant="secondary"
                  onClick={() =>
                    document.getElementById("restore-file")?.click()
                  }
                >
                  ファイルを選択
                </Button>
                <input
                  hidden
                  id="restore-file"
                  type="file"
                  accept=".zip"
                  onChange={(e) => {
                    const files = Array.from(e.target.files || []);
                    leave(() => selectFile(files));
                    e.target.value = "";
                  }}
                />
              </div>
            )}
            {passField}
            <div className="bk-actions">
              <Button
                isDisabled={!selected || !enabled || !!busy}
                onClick={verify}
              >
                {only ? "検証のみ実行" : "検証して次へ"}
              </Button>
              {!stored && ident && (
                <Button variant="link" onClick={() => discard(false)}>
                  一時ファイルを破棄
                </Button>
              )}
              <span>検証だけで終了できます。</span>
            </div>
          </>
        )}
        {step === 1 && checked && summary && (
          <>
            <Alert
              isInline
              variant="success"
              title="暗号化ファイルの検証に成功しました"
            >
              隔離先は未作成です。
              {!only && "検証の有効期限（JST） " + stamp(checked.expires)}
            </Alert>
            <H>復元内容と互換性</H>
            <Facts
              items={[
                ["検証した対象", ident],
                ["作成日時（JST）", stamp(summary.snapshot_at)],
                ["作成元の版", summary.version || "記録なし"],
                ["移行先の版", control?.current_version || "確認中"],
                [
                  "管理 DB",
                  "形式 " +
                    summary.schema +
                    (summary.schema !== 13
                      ? " → 13 ・ 初回起動時に移行予定"
                      : " ・ 移行不要"),
                ],
                [
                  "収録範囲",
                  profiles[summary.profile] +
                    " ・ " +
                    summary.project_count +
                    " Project",
                ],
                [
                  "Config 世代",
                  summary.profile === "management"
                    ? "対象外"
                    : summary.config_history === "all"
                      ? "全保持分"
                      : "最新保存分",
                ],
                [
                  "容量",
                  summary.files +
                    " ファイル ・ " +
                    bytes(summary.logical_bytes),
                ],
                [
                  "追加対象",
                  [
                    summary.operations && "Operations",
                    summary.images && "イメージ",
                    summary.config_git && "Config Git",
                  ]
                    .filter(Boolean)
                    .join("、") || "なし",
                ],
                [
                  "未収録",
                  [
                    summary.profile === "management" && "Config",
                    !summary.operations && "Operations",
                    !summary.images && "イメージ",
                    !summary.config_git && "Config Git",
                  ]
                    .filter(Boolean)
                    .join("、") || "追加対象の除外なし",
                ],
              ]}
            />
            {only ? (
              <p>
                検証専用です。復元する場合は一覧の「復元」を選択してください。
              </p>
            ) : (
              <>
                <Alert
                  isInline
                  variant="warning"
                  title="復元元のアカウントと権限が引き継がれます"
                >
                  提供元を確認してください。旧セッションを失効させ、外部接続は停止します。復元時にパスフレーズの再入力が必要です。
                </Alert>
                <H>復元方法</H>
                <div className="bk-choices">
                  {[false, true].map((v) => (
                    <label
                      key={String(v)}
                      className={adopt === v ? "bk-selected" : ""}
                    >
                      <input
                        type="radio"
                        name="method"
                        checked={adopt === v}
                        onChange={() => setAdopt(v)}
                      />
                      {v ? "現在の環境を置き換える" : "隔離先だけに復元"}
                    </label>
                  ))}
                </div>
                <p>
                  {adopt
                    ? "まず隔離復元し、起動許可の後に正式採用を予約します。通常の再起動で切り替わります。"
                    : "通常起動の環境は変わりません。後から環境管理で正式採用できます。"}
                </p>
                {passField}
                {auth}
              </>
            )}
            <div className="bk-actions">
              <Button variant="link" isInline onClick={() => discard(true)}>
                検証だけで終了
              </Button>
              <Button variant="link" isInline onClick={() => discard(false)}>
                復元元を選び直す
              </Button>
            </div>
          </>
        )}
        {step === 2 && restored && (
          <>
            <Alert isInline variant="success" title="隔離復元が完了しました">
              起動はまだ許可されていません。
            </Alert>
            <H>隔離先の起動を許可</H>
            <Facts
              items={[
                ["復元 ID", restored.id],
                ["Project", restored.summary?.project_count],
                [
                  "成果物",
                  "収録 " +
                    (restored.artifacts?.available || 0) +
                    " ・ 一部不足 " +
                    (restored.artifacts?.partial || 0) +
                    " ・ 未収録 " +
                    (restored.artifacts?.not_in_backup || 0),
                ],
                [
                  "その他の Job",
                  "結果なし " +
                    (restored.artifacts?.no_result || 0) +
                    " ・ 対応先なし " +
                    (restored.artifacts?.unmapped_root || 0) +
                    " ・ 非対応 " +
                    (restored.artifacts?.unsupported_result || 0),
                ],
                ["セッション失効", restored.sessions],
                [
                  "中断 Job",
                  String(restored.interrupted) + " 件 ・ 自動再送なし",
                ],
                ["外部連携", "外部送信・AI・MCP は停止中"],
              ]}
            />
            <Alert isInline title="停止中の隔離先だけが対象です" variant="info">
              固定した内容を再検証します。現在の環境からの自動切替や自動起動は行いません。
            </Alert>
            {auth}
            <Button isInline variant="link" onClick={() => go(3)}>
              後で実行履歴から続ける
            </Button>
          </>
        )}
        {step === 3 && restored && (
          <>
            <Alert isInline variant="success" title="起動許可済み">
              起動許可時点では未起動です。現在の WebUI は引き続き利用できます。
            </Alert>
            <H>次の操作</H>
            <p>
              {adopt
                ? "置換は未予約です。正式採用を確認し、予約後に通常の WebUI を再起動してください。"
                : "通常の再起動では現在の環境を使用します。復元先を通常起動で使うには正式採用を予約してください。"}
            </p>
            <Button
              variant={adopt ? "primary" : "secondary"}
              onClick={() => {
                go(4);
                setTarget(restored!.id);
              }}
            >
              正式採用を確認
            </Button>
            <strong>隔離先だけを試す場合</strong>
            <p>
              ポートの空きと対象機器の二重管理に注意してください。試用後は隔離先を停止します。
            </p>
            {restored.config && (
              <CliCode
                label="一時起動例（開発環境）"
                code={
                  "uv run python alred.py webui --config '" +
                  restored.config.replaceAll("'", "'\\''") +
                  "' --port 11081"
                }
              />
            )}
            <p>
              復元元のアカウントで再ログインし、権限、登録内容、外部接続設定を確認してください。
            </p>
            <Button variant="secondary" onClick={() => go(3)}>
              実行履歴を確認
            </Button>
          </>
        )}
      </Panel>
      <aside>
        <Panel>
          <H>
            <DatabaseIcon /> 復元の対象
          </H>
          <Facts
            items={[
              ["復元元", stored ? "保管済み" : "アップロード"],
              ["選択中", selected || "未選択"],
              ["復元先", restored?.id || "新しい隔離領域"],
              ["空き容量", bytes(control?.available)],
            ]}
          />
          <strong>
            <CheckCircleIcon /> 現在の管理データを上書きしません
          </strong>
          <p>復元後も自動で切り替わりません。</p>
        </Panel>
        <details>
          <summary>CLI から復元する場合</summary>
          <p>
            大容量のバックアップや WebUI の起動障害時は既存 CLI が利用できます。
          </p>
          {["verify", "restore-check", "restore-activate"].map((command) => (
            <code key={command}>alred webui backup {command} --help</code>
          ))}
        </details>
      </aside>
    </div>,
    <Panel key="history">
      <H>実行履歴</H>
      <div className="bk-actions">
        <p>
          自分の復元関連の操作を新しい順に最大 100
          件表示します。作成の結果は一覧から確認できます。
        </p>
        <Button variant="secondary" onClick={() => reload((n) => n + 1)}>
          履歴を更新
        </Button>
      </div>
      {control?.items.length === 0 && <p>実行記録はありません。</p>}
      {control?.items.map((row) => (
        <section key={row.id} className="bk-history">
          <div className="bk-actions">
            <strong>{actions[row.kind]}</strong>
            <Label
              color={
                row.status === "unknown" || row.status === "failed"
                  ? "orange"
                  : "blue"
              }
            >
              {status[row.status]}
            </Label>
            <span>
              {stamp(row.at)} JST ・ {row.actor}
            </span>
            {row.kind === "restore" &&
              ["prepared", "authorized"].includes(row.status) && (
                <Button variant="secondary" onClick={() => resume(row.id)}>
                  {row.status === "prepared"
                    ? "起動許可の確認に戻る"
                    : "起動手順を確認"}
                </Button>
              )}
          </div>
          <small>
            {row.restore_id ? "復元 ID " + row.restore_id : "ID " + row.id}
            {row.reason && " ・ " + row.reason}
          </small>
          {row.code && (
            <p>
              {row.code} ・ {row.message}
            </p>
          )}
        </section>
      ))}
    </Panel>,
    <EnvironmentPanel
      key="environments"
      selected={target}
      request={request}
      manage={manage}
      run={run}
      disabled={!!busy || disabled}
    />,
    <Panel key="settings">
      <H>バックアップと復元の設定</H>
      {control && (
        <Facts
          items={[
            ["復元専用領域", control.directory],
            ["アップロード上限", bytes(control.upload_limit)],
            ["復号・展開上限", "各 " + bytes(control.expansion_limit)],
            ["検証の有効期間", control.lifetime / 60 + " 分"],
            ["空き容量", bytes(control.available)],
            ["自動削除", "保管済み・隔離先は対象外"],
          ]}
        />
      )}
      {settings}
    </Panel>,
  ];
  return (
    <section
      className="backup-workspace"
      aria-label="バックアップ管理"
      ref={panel}
    >
      <Title headingLevel="h1">バックアップ・復元</Title>
      <ManualHelp api={request} topic="backup-overview" label="この画面のヘルプ" />
      <p>
        全登録 Project と Web
        管理データが対象です。ヘッダーの絞り込みは適用されません。稼働中の機器・kind
        内部データは含みません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && (
        <p role="status">
          <Spinner size="md" /> {busy}
        </p>
      )}
      <Tabs
        id="backup-tabs"
        activeKey={tab}
        onSelect={(_, k) => {
          if (!busy && !disabled && tab !== k) leave(() => go(Number(k)));
        }}
        tabListAriaLabel="バックアップ管理メニュー"
      >
        {names.map((name, i) => (
          <Tab
            key={name}
            eventKey={i}
            isDisabled={(!!busy || disabled) && tab !== i}
            title={
              <TabTitleText>
                <span className={i < 2 || i === 3 || i === 4 ? "bk-wide" : ""}>
                  {name}
                </span>
                {(i < 2 || i === 3 || i === 4) && (
                  <span className="bk-short" aria-hidden="true">
                    {["作成", "一覧", "", "履歴", "環境"][i]}
                  </span>
                )}
              </TabTitleText>
            }
          >
            {i === tab && (
              <fieldset className="bk-pane" disabled={!!busy}>
                {forms[i]}
              </fieldset>
            )}
          </Tab>
        ))}
      </Tabs>
    </section>
  );
}
