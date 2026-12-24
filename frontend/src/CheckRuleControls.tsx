import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";

type API = {
  get: (path: string) => Promise<any>;
  post: (path: string, body: object) => Promise<any>;
  root: string;
};
export const labels: Record<string, string> = {
  create: "登録",
  edit: "編集",
  disable: "無効化",
  end: "終了",
  enable: "再有効化",
  restore: "復元保留",
  ended: "終了済み",
  suspended: "復元保留",
  expired: "期限切れ",
  active: "有効",
  scheduled: "開始待ち",
  disabled: "無効",
};
const stamp = (v: number | null) =>
  v === null ? "無期限" : new Date(v * 1000).toLocaleString();
const mode: Record<string, string> = {
  exact: "完全一致",
  contains: "部分一致",
  prefix: "前方一致",
  suffix: "後方一致",
  regex: "正規表現",
};
function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
    v.toString(16).padStart(2, "0"),
  ).join("");
}
function Policy({ p, prior = false }: { p: any; prior?: boolean }) {
  return (
    <>
      <p>
        {p.condition.profile} ／ {p.condition.check_id} ／{" "}
        {p.condition.result === "both" ? "FAIL と WARN" : p.condition.result} ／{" "}
        {mode[p.condition.mode]}
        {p.condition.ignore_case ? "（大小文字を無視）" : ""}
      </p>
      <code>{p.condition.term}</code>
      <p>
        開始 {stamp(p.start)} ／ 終了 {stamp(p.until)}
        {p.period.review && " ／ 見直し " + p.period.review}
      </p>
      <p>
        詳細変化時　
        {p.on_change === "hold"
          ? "保留"
          : p.on_change === "warn"
            ? "警告して継続"
            : "継続"}
        {p.ticket && " ／ " + p.ticket}
      </p>
      {p.targets.map((t: any) => (
        <details key={t.fabric} open>
          <summary>
            Fabric {t.fabric}（{Object.keys(t.devices).length} 台） ／ {t.risk}
          </summary>
          <p>
            {prior ? "前回試算時" : "試算時"}　候補 {t.candidates} 事象・残る{" "}
            {t.remaining} 検査・保留 {t.held} 検査
          </p>
          {t.warnings.map((w: string) => (
            <p key={w}>{w}</p>
          ))}
          <p>
            {Object.entries(t.devices)
              .map(
                ([id, h]) =>
                  String(h) + (t.unmatched.includes(id) ? "（候補なし）" : ""),
              )
              .join("、")}
          </p>
          {!!t.unmatched.length && (
            <strong>
              候補がない {t.unmatched.length}{" "}
              台も対象です。今後の一致に適用します。
            </strong>
          )}
        </details>
      ))}
    </>
  );
}

function UpdateSummary({
  old,
  review,
  reason,
}: {
  old: any;
  review: any;
  reason: string;
}) {
  const before = old.policy,
    after = review.policy;
  const changes = [
    old.action === "enable" ? "再有効化" : "",
    old.history.find((h: any) => h.version === old.version)?.reason !== reason
      ? "理由"
      : "",
    before.ticket !== after.ticket ? "チケット番号" : "",
    before.period.review !== after.period.review ? "見直し日" : "",
    before.period.zone !== after.period.zone ? "地域" : "",
    before.start !== after.start ? "開始日時" : "",
    before.until !== after.until ? "終了日時" : "",
    before.period.kind !== after.period.kind ? "適用期間の指定方法" : "",
    before.on_change !== after.on_change ? "詳細変化時の扱い" : "",
    before.condition.result !== after.condition.result ? "対象の判定" : "",
    before.condition.term !== after.condition.term ? "詳細" : "",
    before.condition.mode !== after.condition.mode ? "一致方式" : "",
    before.condition.ignore_case !== after.condition.ignore_case
      ? "大文字・小文字"
      : "",
  ].filter(Boolean);
  const devices = (policy: any) => {
    const items = new Map<string, string>();
    for (const t of policy.targets)
      for (const [id, host] of Object.entries(t.devices))
        items.set(
          JSON.stringify([t.fabric, id]),
          t.fabric + " ／ " + host + "（" + id + "）",
        );
    return items;
  };
  const prev = devices(before),
    next = devices(after);
  const added = [...next].filter(([key]) => !prev.has(key));
  const removed = [...prev].filter(([key]) => !next.has(key));
  if (added.length || removed.length) changes.push("対象機器");
  if (
    after.targets.some(
      (t: any) =>
        !before.targets.some(
          (v: any) =>
            v.fabric === t.fabric &&
            v.source === t.source &&
            v.artifact === t.artifact,
        ),
    )
  )
    changes.push("試算資料");
  const extended =
    before.until !== null &&
    (after.until === null || after.until > before.until);
  return (
    <section aria-label="更新の差分">
      <p>
        <strong>
          版 {old.version} → 版 {old.version + 1}　
          {changes.join("、") || "登録条件に変更なし"}
        </strong>
      </p>
      <p>
        対象機器（Fabric ごと）　{prev.size} → {next.size} 台 ／ 追加{" "}
        {added.length} 台・解除 {removed.length} 台
      </p>
      {added.map(([k, v]) => (
        <p key={k}>追加　{v}</p>
      ))}
      {removed.map(([k, v]) => (
        <p key={k}>解除　{v}</p>
      ))}
      <p>
        開始　{stamp(before.start)} → {stamp(after.start)}
        <br />
        終了　{stamp(before.until)} → {stamp(after.until)}
      </p>
      {extended && (
        <Alert
          variant="warning"
          isInline
          title={
            after.until === null
              ? "有効期間を無期限に変更します。"
              : "有効期間を延長します。"
          }
        />
      )}
      <p>
        {review.recalculated
          ? "変更後の影響を自動試算しました。"
          : "対象と一致条件は変わらず、有効期間も広がらないため再試算は不要です。件数は前回の試算値です。"}
      </p>
      <details>
        <summary>変更前（版 {old.version}）</summary>
        <p>
          理由　
          {old.history.find((h: any) => h.version === old.version)?.reason}
        </p>
        <Policy p={before} prior />
      </details>
      <h4>更新後</h4>
    </section>
  );
}

export function RuleConfirmation({
  root,
  get,
  post,
  change,
  old,
  back,
  done,
}: API & {
  change: any;
  old?: any;
  back: () => void;
  done: (s: string) => void;
}) {
  const [body] = useState(() => ({ ...change, request_id: requestId() }));
  const [review, setReview] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false),
    [password, setPassword] = useState(""),
    [uncertain, setUncertain] = useState(false);
  const head = useRef<HTMLHeadingElement>(null);
  const stopping = ["disable", "end"].includes(body.action);
  const updating = ["edit", "enable"].includes(body.action);
  const caption = updating ? "更新" : labels[body.action];
  const [acknowledged, setAcknowledged] = useState<string[]>([]);
  const warnings: string[] =
    updating && review?.recalculated
      ? review.policy.targets
          .filter((t: any) => ["High", "Critical"].includes(t.risk))
          .map((t: any) => t.fabric)
      : [];
  const pending = warnings.some((f) => !acknowledged.includes(f));
  useEffect(() => {
    let active = true;
    head.current?.focus();
    post(root + "/review", body)
      .then((r) => {
        if (active) setReview(r);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  function success(r: any) {
    done(
      caption +
        "しました。ルール ID " +
        r.id +
        " ／ 版 " +
        r.version +
        "。過去の確定結果は変わりません。",
    );
  }
  async function send(check: boolean) {
    if (busy) return;
    setBusy(true);
    setError("");
    setPassword("");
    try {
      if (check) {
        const r = await get(root + "/requests/" + body.request_id);
        if (r.found) success(r);
        else
          setError(
            "確定記録がありません。再操作の前にルール一覧を確認してください。",
          );
      } else {
        const r = await post(root + "/commit", {
          change: body,
          confirmed,
          seal: review.seal,
          current_password: password,
        });
        success(r.result);
      }
    } catch (e: any) {
      setError(e.message);
      if (!e.status || e.status >= 500) setUncertain(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="exception-confirm">
      <h3 ref={head} tabIndex={-1}>
        {caption}内容の確認
      </h3>
      {error && <Alert isInline variant="danger" title={error} />}
      {!review && !error && <p>権限と対象を再確認しています…</p>}
      {review && (
        <>
          {updating && (
            <UpdateSummary old={old} review={review} reason={body.reason} />
          )}
          <Policy p={review.policy} prior={!review.recalculated} />
          {warnings.map((fabric) => (
            <label key={fabric}>
              <input
                type="checkbox"
                checked={acknowledged.includes(fabric)}
                onChange={(e) =>
                  setAcknowledged(
                    e.target.checked
                      ? [...acknowledged, fabric]
                      : acknowledged.filter((f) => f !== fabric),
                  )
                }
              />
              Fabric {fabric} の警告と一致範囲を確認しました
            </label>
          ))}
          {review.overlaps.length > 0 && (
            <Alert
              isInline
              variant="warning"
              title={
                "重複する可能性のあるルール　" + review.overlaps.join("、")
              }
            >
              同じ事象は一度だけ除外します。
            </Alert>
          )}
          <p>理由　{body.reason}</p>
          <p>
            {stopping
              ? body.action === "end"
                ? "終了したルールは再開できません。"
                : "再有効化には再試算が必要です。"
              : "選択した全 Fabric にまとめて登録します。次回以降の通常点検に適用し、元の判定や作業可否は変更しません。"}
          </p>
          <p>
            要求 ID　<code>{body.request_id}</code>
          </p>
          {uncertain ? (
            <Button isDisabled={busy} onClick={() => void send(true)}>
              確定状態を照会
            </Button>
          ) : (
            <>
              <label>
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />{" "}
                対象機器・期間・影響範囲を確認しました
              </label>
              <label>
                現在のパスワード
                <input
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  maxLength={128}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <small>
                本人確認後にログインセッションを更新します。未保存の一時会話は終了します。
              </small>
            </>
          )}
        </>
      )}
      <div className="exception-actions">
        <Button variant="secondary" isDisabled={busy} onClick={back}>
          戻る
        </Button>
        {review && !uncertain && (
          <Button
            variant={body.action === "end" ? "danger" : "primary"}
            isDisabled={busy || pending || !confirmed || !password}
            onClick={() => void send(false)}
          >
            {caption}を確定
          </Button>
        )}
      </div>
    </section>
  );
}

type UnknownPolicy = {
  revision: number;
  include: boolean;
  overrides: Record<string, boolean>;
};
const policyLabel = (include: boolean) =>
  include ? "判定に含める" : "判定に含めない";

function UnknownSettings({
  root,
  post,
  policy,
  profiles,
  updated,
  reload,
}: Pick<API, "root" | "post"> & {
  policy: UnknownPolicy;
  profiles: string[];
  updated: (next: UnknownPolicy) => void;
  reload: () => void;
}) {
  const [draft, setDraft] = useState<UnknownPolicy | null>(null);
  const [password, setPassword] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const active = draft ?? policy;
  const changes = profiles.filter(
    (p) => policy.overrides[p] !== active.overrides[p],
  );
  function reset(next: UnknownPolicy | null) {
    setConfirmed(false);
    setPassword("");
    setError("");
    setDraft(next);
  }
  async function save() {
    if (!draft || busy || !confirmed || !password) return;
    setBusy(true);
    setError("");
    try {
      const r = await post(root + "/unknown-policy", {
        ...draft,
        current_password: password,
        confirmed,
      });
      updated(r.result);
      reset(null);
    } catch (e: any) {
      setError(e.message);
      setPassword("");
      setConfirmed(false);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="unknown-settings" aria-label="UNKNOWN の判定設定">
      <Title headingLevel="h2" size="lg">
        UNKNOWN の判定設定
      </Title>
      <p>
        Web 通常点検の運用判定に、未実施を含む UNKNOWN
        を反映するか選びます。件数と根拠は残ります。UNKNOWN
        を含めず、ほかに評価できる検査がない場合は N/A です。
      </p>
      <p>
        Project の既定　<strong>{policyLabel(active.include)}</strong>　設定版{" "}
        {policy.revision}
      </p>
      {!draft ? (
        <>
          <Button variant="secondary" onClick={() => reset(policy)}>
            判定設定を編集
          </Button>
          <p>
            Profile 別の設定（個別指定 {Object.keys(policy.overrides).length}{" "}
            件）
          </p>
          <div className="account-table-scroll">
            <table className="account-table" aria-label="Profile 別の判定設定">
              <thead>
                <tr>
                  <th>Profile</th>
                  <th>個別設定</th>
                  <th>適用される設定</th>
                </tr>
              </thead>
              <tbody>
                {profiles.map((p) => (
                  <tr key={p}>
                    <th scope="row">{p}</th>
                    <td>
                      {policy.overrides[p] === undefined
                        ? "既定を使用"
                        : policyLabel(policy.overrides[p])}
                    </td>
                    <td>
                      {policyLabel(policy.overrides[p] ?? policy.include)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <fieldset disabled={busy}>
          <label>
            <input
              type="checkbox"
              checked={draft.include}
              onChange={(e) => reset({ ...draft, include: e.target.checked })}
            />{" "}
            Project の既定で UNKNOWN を判定に含める
          </label>
          <p>
            含める場合の優先順位は PLAN_ERROR、FAIL、UNKNOWN、WARN、PASS、N/A
            の順です。
          </p>
          <div className="exception-grid">
            {profiles.map((p) => (
              <label key={p}>
                {p}
                <select
                  aria-label={p}
                  value={
                    draft.overrides[p] === undefined
                      ? "inherit"
                      : String(draft.overrides[p])
                  }
                  onChange={(e) => {
                    const overrides = { ...draft.overrides };
                    if (e.target.value === "inherit") delete overrides[p];
                    else overrides[p] = e.target.value === "true";
                    reset({ ...draft, overrides });
                  }}
                >
                  <option value="inherit">
                    既定を使用（{policyLabel(draft.include)}）
                  </option>
                  <option value="true">判定に含める</option>
                  <option value="false">判定に含めない</option>
                </select>
              </label>
            ))}
          </div>
          {(changes.length > 0 || draft.include !== policy.include) && (
            <>
              <p>
                変更対象　
                {[
                  ...(draft.include !== policy.include
                    ? ["Project の既定"]
                    : []),
                  ...changes,
                ].join("、")}
              </p>
              <label>
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />{" "}
                過去の確定実績を含め、次の表示から運用判定が変わることを確認しました。元判定・作業可否は変わりません。
              </label>
              <label>
                現在のパスワード
                <input
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <Button
                isDisabled={!password || !confirmed || busy}
                onClick={() => void save()}
              >
                判定設定を保存
              </Button>
            </>
          )}
          <Button variant="link" onClick={() => reset(null)}>
            取消
          </Button>
          {error && (
            <Alert isInline variant="warning" title={error}>
              <Button variant="link" onClick={reload}>
                保存状態を再読み込み
              </Button>
            </Alert>
          )}
        </fieldset>
      )}
    </section>
  );
}

export function RuleList({
  get,
  post,
  root,
  edit,
  profile,
  selectProfile,
}: {
  edit: (r: any) => void;
  profile: string;
  selectProfile: (p: string) => void;
} & API) {
  const [policy, setPolicy] = useState<UnknownPolicy>();
  const [profiles, setProfiles] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [rules, setRules] = useState<any[]>([]),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [pending, setPending] = useState<any>(null),
    [reason, setReason] = useState(""),
    [confirm, setConfirm] = useState(false);
  const [query, setQuery] = useState(""),
    [refresh, reload] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setRules([]);
    setError("");
    get(root + "/rules")
      .then((r) => {
        if (active) {
          setRules(r.items);
          setPolicy(r.unknown_policy);
          setProfiles(r.profiles);
          setLoading(false);
        }
      })
      .catch((e) => {
        if (active) {
          setError(e.message);
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, [root, refresh]);
  const groups = new Map<string, any[]>(profiles.map((p) => [p, []]));
  for (const rule of rules) {
    const name = rule.policy.condition.profile;
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name)!.push(rule);
  }
  const [settings, setSettings] = useState(false);
  const [detail, setDetail] = useState<any>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (detail) dialog.current?.showModal();
  }, [detail]);
  const [fabric, setFabric] = useState("");
  const [status, setStatus] = useState("");
  const [result, setResult] = useState("");
  const [attention, setAttention] = useState("");
  const [page, setPage] = useState(0);
  const [size, setSize] = useState(25);
  const [sort, setSort] = useState({ key: "profile", ascending: true });
  const fabrics = [
    ...new Set<string>(
      rules.flatMap((r) => r.policy.targets.map((t: any) => t.fabric)),
    ),
  ].sort();
  function flags(r: any) {
    return [
      !r.eligible && r.status === "active" && "権限保留",
      r.review_due && "見直し期限",
      r.status === "suspended" && "復元保留",
      r.status === "active" &&
        r.policy.until &&
        r.policy.until < Date.now() / 1000 + 7 * 86400 &&
        "7 日以内に終了",
      !r.matches && "実績なし",
    ].filter(Boolean);
  }
  function sortValue(r: any) {
    switch (sort.key) {
      case "check":
        return r.policy.condition.check_id;
      case "status":
        return labels[r.status];
      case "until":
        return r.policy.until ?? Infinity;
      case "matches":
        return r.matches;
      default:
        return r.policy.condition.profile;
    }
  }
  const shown = rules
    .filter((r) => {
      const c = r.policy.condition;
      return (
        (!profile || c.profile === profile) &&
        (!status || r.status === status) &&
        (!fabric || r.policy.targets.some((t: any) => t.fabric === fabric)) &&
        (!result || c.result === result || c.result === "both") &&
        (!attention || flags(r).includes(attention)) &&
        JSON.stringify([r.id, r.policy, labels[r.status], mode[c.mode]])
          .toLowerCase()
          .includes(query.trim().toLowerCase())
      );
    })
    .sort((a, b) => {
      const x = sortValue(a),
        y = sortValue(b);
      return (x < y ? -1 : x > y ? 1 : 0) * (sort.ascending ? 1 : -1);
    });
  const pages = Math.max(1, Math.ceil(shown.length / size));
  const current = Math.min(page, pages - 1);
  function resetPage() {
    setPage(0);
    setPending(null);
  }
  function header(key: string, name: string) {
    return (
      <th
        aria-sort={
          sort.key === key
            ? sort.ascending
              ? "ascending"
              : "descending"
            : "none"
        }
      >
        <button
          type="button"
          onClick={() => {
            resetPage();
            setSort({ key, ascending: sort.key !== key || !sort.ascending });
          }}
        >
          {name} {sort.key === key ? (sort.ascending ? "↑" : "↓") : "↕"}
        </button>
      </th>
    );
  }
  return (
    <div className="rule-list">
      {!confirm && (
        <div className="rule-switch">
          <Button
            aria-pressed={!settings}
            variant={!settings ? "primary" : "secondary"}
            onClick={() => setSettings(false)}
          >
            除外ルール
          </Button>
          <Button
            aria-pressed={settings}
            variant={settings ? "primary" : "secondary"}
            onClick={() => {
              setPending(null);
              setSettings(true);
            }}
          >
            判定設定（UNKNOWN）
          </Button>
        </div>
      )}
      {settings && notice && (
        <Alert variant="success" title={notice} isInline />
      )}
      {error && <Alert variant="warning" title={error} isInline />}
      {loading && <p role="status">ルールを読み込んでいます…</p>}
      {settings && policy && !loading && !error && !confirm && (
        <UnknownSettings
          root={root}
          post={post}
          policy={policy}
          profiles={profiles}
          updated={(v) => {
            setPolicy(v);
            setNotice("UNKNOWN の判定設定を保存しました。");
          }}
          reload={() => reload(refresh + 1)}
        />
      )}
      {!settings && (
        <section aria-label="Profile 別の除外ルール">
          {notice && <Alert variant="success" title={notice} isInline />}
          <Title headingLevel="h2" size="lg">
            Profile 別の除外ルール
            {!loading &&
              !error &&
              `（表示 ${shown.length} 件 ／ 全 ${rules.length} 件）`}
          </Title>
          {!loading && !error && !confirm && (
            <div className="rule-filters" onChange={resetPage}>
              <label>
                表示・新規作成の Profile
                <select
                  aria-label="表示・新規作成の Profile"
                  value={profile}
                  onChange={(e) => {
                    setPending(null);
                    selectProfile(e.target.value);
                  }}
                >
                  <option value="">すべての Profile</option>
                  {[...groups].map(([p, items]) => (
                    <option key={p} value={p}>
                      {p}（{items.length} 件）
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Fabric
                <select
                  aria-label="Fabric"
                  value={fabric}
                  onChange={(e) => setFabric(e.target.value)}
                >
                  <option value="">すべて</option>
                  {fabrics.map((f) => (
                    <option key={f}>{f}</option>
                  ))}
                </select>
              </label>
              <label>
                状態
                <select
                  aria-label="状態"
                  value={status}
                  onChange={(e) => setStatus(e.target.value)}
                >
                  <option value="">すべて</option>
                  {[
                    "active",
                    "scheduled",
                    "expired",
                    "disabled",
                    "suspended",
                    "ended",
                  ].map((k) => (
                    <option value={k} key={k}>
                      {labels[k]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                対象判定
                <select
                  aria-label="対象判定"
                  value={result}
                  onChange={(e) => setResult(e.target.value)}
                >
                  <option value="">すべて</option>
                  <option>FAIL</option>
                  <option>WARN</option>
                  <option value="both">両方を対象</option>
                </select>
              </label>
              <label>
                要確認
                <select
                  aria-label="要確認"
                  value={attention}
                  onChange={(e) => setAttention(e.target.value)}
                >
                  <option value="">すべて</option>
                  {[
                    "7 日以内に終了",
                    "見直し期限",
                    "実績なし",
                    "権限保留",
                    "復元保留",
                  ].map((f) => (
                    <option key={f}>{f}</option>
                  ))}
                </select>
              </label>
              <label>
                ルール・機器・Fabric を検索
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </label>
              <Button
                variant="link"
                onClick={() => {
                  resetPage();
                  selectProfile("");
                  setStatus("");
                  setResult("");
                  setAttention("");
                  setFabric("");
                  setQuery("");
                }}
              >
                絞り込みを解除
              </Button>
            </div>
          )}
          {!loading && !error && !rules.length && (
            <p>この Project に登録済みのルールはありません。</p>
          )}
          {loading || error || !rules.length ? null : pending && confirm ? (
            <RuleConfirmation
              {...{ root, get, post }}
              old={pending.row}
              change={{
                action: pending.action,
                id: pending.row.id,
                version: pending.row.version,
                reason,
              }}
              back={() => setConfirm(false)}
              done={(s) => {
                setNotice(s);
                setConfirm(false);
                setPending(null);
                reload(refresh + 1);
              }}
            />
          ) : (
            <>
              {!shown.length ? (
                <p>条件に一致する除外ルールはありません。</p>
              ) : (
                <>
                  <section
                    aria-label={(profile || "全 Profile") + " の除外ルール"}
                    className="account-table-scroll"
                    tabIndex={0}
                  >
                    <table
                      className="account-table rule-table"
                      aria-label="除外ルール一覧"
                    >
                      <thead>
                        <tr>
                          {header("profile", "Profile")}
                          {header("check", "チェック・詳細")}
                          <th>対象判定・条件</th>
                          <th>対象</th>
                          {header("status", "状態")}
                          {header("until", "終了日時")}
                          {header("matches", "実績")}
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {shown
                          .slice(current * size, (current + 1) * size)
                          .map((r) => {
                            const c = r.policy.condition;
                            return (
                              <React.Fragment key={r.id}>
                                <tr>
                                  <td>{c.profile}</td>
                                  <th scope="row">
                                    <button
                                      type="button"
                                      className="rule-open"
                                      aria-haspopup="dialog"
                                      onClick={() => setDetail(r)}
                                    >
                                      {c.check_id}
                                    </button>
                                    <small>版 {r.version}</small>
                                  </th>
                                  <td>
                                    {c.result === "both"
                                      ? "FAIL・WARN"
                                      : c.result}{" "}
                                    ／ {mode[c.mode]}
                                    <code title={c.term}>{c.term}</code>
                                  </td>
                                  <td>
                                    {
                                      new Set(
                                        r.policy.targets.flatMap((t: any) =>
                                          Object.keys(t.devices),
                                        ),
                                      ).size
                                    }{" "}
                                    台
                                    <small>
                                      {r.policy.targets.length === 1
                                        ? r.policy.targets[0].fabric
                                        : r.policy.targets.length + " Fabric"}
                                    </small>
                                  </td>
                                  <td>
                                    <strong
                                      className={"rule-state " + r.status}
                                    >
                                      {labels[r.status]}
                                    </strong>
                                    {flags(r).map((f) => (
                                      <small key={f}>{f}</small>
                                    ))}
                                  </td>
                                  <td>{stamp(r.policy.until)}</td>
                                  <td>
                                    {r.matches} 事象
                                    {r.matches > 0 && (
                                      <small>最終 {stamp(r.last)}</small>
                                    )}
                                  </td>
                                  <td>
                                    <div className="exception-actions">
                                      {[
                                        "active",
                                        "scheduled",
                                        "expired",
                                      ].includes(r.status) && (
                                        <Button
                                          variant="secondary"
                                          onClick={() =>
                                            edit({ ...r, action: "edit" })
                                          }
                                        >
                                          編集
                                        </Button>
                                      )}
                                      {["disabled", "suspended"].includes(
                                        r.status,
                                      ) && (
                                        <Button
                                          variant="secondary"
                                          onClick={() =>
                                            edit({ ...r, action: "enable" })
                                          }
                                        >
                                          再有効化
                                        </Button>
                                      )}
                                      {["disable", "end"]
                                        .filter((action) =>
                                          action === "disable"
                                            ? ["active", "scheduled"].includes(
                                                r.status,
                                              )
                                            : r.status !== "ended",
                                        )
                                        .map((action) => (
                                          <Button
                                            variant="link"
                                            key={action}
                                            onClick={() => {
                                              setPending({ row: r, action });
                                              setReason("");
                                              setNotice("");
                                            }}
                                          >
                                            {labels[action]}
                                          </Button>
                                        ))}
                                    </div>
                                  </td>
                                </tr>
                                {pending?.row === r && (
                                  <tr>
                                    <td colSpan={8}>
                                      <div className="exception-actions">
                                        <label>
                                          {c.check_id} の
                                          {labels[pending.action]}理由（必須）
                                          <input
                                            autoFocus
                                            maxLength={150}
                                            value={reason}
                                            onChange={(e) =>
                                              setReason(e.target.value)
                                            }
                                          />
                                        </label>
                                        <Button
                                          onClick={() => setConfirm(true)}
                                          isDisabled={!reason.trim()}
                                        >
                                          {labels[pending.action]}内容を確認
                                        </Button>
                                        <Button
                                          variant="link"
                                          onClick={() => setPending(null)}
                                        >
                                          取消
                                        </Button>
                                      </div>
                                    </td>
                                  </tr>
                                )}
                              </React.Fragment>
                            );
                          })}
                      </tbody>
                    </table>
                  </section>
                  <div className="rule-pages">
                    <label>
                      表示件数
                      <select
                        aria-label="表示件数"
                        value={size}
                        onChange={(e) => {
                          resetPage();
                          setSize(Number(e.target.value));
                        }}
                      >
                        {[25, 50, 100].map((n) => (
                          <option key={n}>{n}</option>
                        ))}
                      </select>
                    </label>
                    <Button
                      variant="link"
                      isDisabled={!current}
                      onClick={() => {
                        setPending(null);
                        setPage(current - 1);
                      }}
                    >
                      前へ
                    </Button>
                    {current + 1} / {pages}
                    <Button
                      variant="link"
                      isDisabled={current + 1 >= pages}
                      onClick={() => {
                        setPending(null);
                        setPage(current + 1);
                      }}
                    >
                      次へ
                    </Button>
                  </div>
                </>
              )}
              {detail && (
                <RuleDetails
                  r={detail}
                  dialog={dialog}
                  close={() => setDetail(null)}
                />
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}

export type Counts = {
  result: string;
  total: number;
  original: Record<string, number>;
  counts: Record<string, number>;
  removed: Record<string, number>;
  partial: number;
  held: number;
};
export type Operational = Counts & {
  ignored_unknown: boolean;
  policy_revision: number;
  raw: string;
  profiles: (Counts & { profile: string; ignored_unknown: boolean })[];
};
type Summary = {
  key: string;
  available: boolean;
  error?: string;
  operational?: Operational;
  remaining: Record<number, string>;
  remaining_fail?: number;
  remaining_warn?: number;
  excludedCount?: number;
  heldCount?: number;
  excluded: Set<number>;
  partial: Set<number>;
  held: Set<number>;
};

export function useAssessmentSummary(
  root: string,
  post: API["post"],
  body: object,
) {
  const key = JSON.stringify([root, body]);
  const [summary, setSummary] = useState<Summary | null>(null);
  useEffect(() => {
    if (!root) return;
    let active = true;
    function receive(r: any, error?: string) {
      if (active)
        setSummary({
          key,
          error,
          available: r.available,
          operational: r.operational,
          remaining: r.remaining || {},
          remaining_fail: r.remaining_fail,
          remaining_warn: r.remaining_warn,
          excludedCount: r.excluded,
          heldCount: r.held,
          excluded: new Set<number>(r.excluded_positions),
          partial: new Set<number>(r.partial_positions),
          held: new Set<number>(r.held_positions),
        });
    }
    post(root + "/assessment", { ...body, summary_only: true })
      .then((r) => receive(r))
      .catch((e) => receive({ available: false }, e.message));
    return () => {
      active = false;
    };
  }, [key]);
  return root && summary?.key === key ? summary : null;
}

export function RuleAssessment({
  root,
  post,
  body,
  locate,
  mode,
  setMode,
  summary,
  allowSimulation,
}: {
  root: string;
  post: API["post"];
  body: object;
  locate: (i: number) => void;
  mode: string;
  setMode: (s: string) => void;
  summary: Summary | null;
  allowSimulation: boolean;
}) {
  const [reply, setReply] = useState<any>(null),
    [current, setCurrent] = useState(false),
    [error, setError] = useState("");
  const [page, setPage] = useState(0),
    [query, setQuery] = useState("");
  useEffect(() => {
    let active = true;
    if (mode !== "original") {
      setReply(null);
      setError("");
      post(root + "/assessment", { ...body, current })
        .then((r) => {
          if (active) setReply(r);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    }
    return () => {
      active = false;
    };
  }, [mode === "original", current, root, JSON.stringify(body)]);
  const rows = (reply?.rows || []).filter(
    (r: any) =>
      (mode === "excluded" ? r.state === "excluded" : r.state !== "excluded") &&
      [r.host, r.check, r.profile, r.detail]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  return (
    <section className="rule-list" aria-label="チェック除外の内訳">
      {mode === "original" &&
        (!summary ? (
          <p role="status">収集時の適用実績を確認しています…</p>
        ) : summary.error ? (
          <Alert
            isInline
            variant="warning"
            title="除外後の件数を確認できません。"
          >
            {summary.error}
          </Alert>
        ) : !summary.available ? (
          <p>
            収集時の適用実績は未記録または未確定です。元の判定を確認してください。
          </p>
        ) : (
          <>
            {summary.operational && (
              <p>
                <strong>
                  運用判定　
                  {summary.operational.result === "NOT_APPLICABLE"
                    ? "N/A"
                    : summary.operational.result}
                  {summary.operational.result === "PASS" &&
                  (summary.excludedCount ?? 0) > 0
                    ? "（除外あり）"
                    : summary.operational.result === "NOT_APPLICABLE"
                      ? "（評価対象なし）"
                      : ""}
                </strong>
                （元判定 {summary.operational.raw}）
                {summary.operational.ignored_unknown && "（UNKNOWN 参考）"}
              </p>
            )}
            <strong>
              除外後の要対応（収集時）　FAIL {summary.remaining_fail} 件 ／ WARN{" "}
              {summary.remaining_warn} 件
            </strong>
            <p>
              除外 {summary.excludedCount} 事象 ／ 保留 {summary.heldCount}{" "}
              事象（要対応に含む）。UNKNOWN
              の扱いは「チェックルールの管理」の判定設定で変更できます。元の判定は変わりません。
            </p>
            {!!summary.excludedCount &&
              !summary.remaining_fail &&
              !summary.remaining_warn && (
                <Alert
                  isInline
                  variant="warning"
                  title="FAIL・WARN はすべて除外されました。元の判定と未確認の項目を確認してください。"
                />
              )}
          </>
        ))}
      <div className="exception-actions">
        {Object.entries({
          original: "元の Checklist",
          remaining: "除外後の要対応",
          excluded: "除外された事象",
        }).map(([v, label]) => (
          <Button
            key={v}
            variant={mode === v ? "primary" : "secondary"}
            aria-pressed={mode === v}
            onClick={() => {
              setMode(v);
              setQuery("");
              setPage(0);
              if (v === "original") {
                setReply(null);
                setCurrent(false);
              }
            }}
          >
            {label}
          </Button>
        ))}
      </div>
      {mode !== "original" && (
        <>
          <strong>
            {current ? "現在のルールで再評価（試算のみ）" : "収集時の適用実績"}
          </strong>
          <p>
            元の判定・作業可否・ダウンロード内容は変わりません。FAIL／WARN
            だけを表示します。
          </p>
          {allowSimulation && (
            <Button
              variant="secondary"
              onClick={() => {
                setCurrent(!current);
                setReply(null);
                setPage(0);
              }}
            >
              {current ? "収集時の適用実績に戻る" : "現在のルールで再評価"}
            </Button>
          )}
          {error && <Alert isInline variant="danger" title={error} />}
          {!reply && !error && <p>内訳を確認しています…</p>}
          {reply && (
            <>
              {reply.available &&
                reply.excluded > 0 &&
                !reply.remaining_checks && (
                  <Alert
                    isInline
                    variant="warning"
                    title="すべて除外・要確認。元の判定は変わりません。"
                  />
                )}
              {!reply.available && (
                <Alert
                  isInline
                  variant="info"
                  title="適用実績が未記録または未確定です。元の異常を残しています。"
                />
              )}
              <p>
                要対応 {reply.remaining_checks} 検査 ／ 除外 {reply.excluded}{" "}
                事象 ／ 保留 {reply.held} 事象
              </p>
              <label>
                機器・チェック・詳細を検索
                <input
                  type="search"
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setPage(0);
                  }}
                />
              </label>
              <p>{rows.length} 件</p>
              {rows
                .slice(page * 50, page * 50 + 50)
                .map((v: any, i: number) => (
                  <article key={i}>
                    <strong>
                      {v.host} ／ {v.profile} ／ {v.check} ／ 元 {v.result}
                    </strong>
                    <p>
                      {v.severity}　{v.detail} ／{" "}
                      {v.state === "held"
                        ? "保留"
                        : v.state === "excluded"
                          ? "除外"
                          : "要対応"}{" "}
                      {v.first && " 初回一致"} {v.changed && " 詳細変化"}
                    </p>
                    {v.held_versions?.length > 0 && (
                      <p>適用を保留した版　{v.held_versions.join("、")}</p>
                    )}
                    {!!v.versions.length && (
                      <p>ルール ID と版　{v.versions.join("、")}</p>
                    )}
                    {[...v.versions, ...(v.held_versions || [])].map(
                      (ref: string) => {
                        const version = reply.references?.[ref];
                        return (
                          version && (
                            <details key={ref}>
                              <summary>適用条件を確認　{ref}</summary>
                              <p>理由　{version.reason}</p>
                              <p>
                                期間　{stamp(version.start)} ～{" "}
                                {stamp(version.until)}
                              </p>
                            </details>
                          )
                        );
                      },
                    )}
                    <Button
                      variant="link"
                      onClick={() => {
                        setMode("original");
                        setCurrent(false);
                        setReply(null);
                        locate(v.position);
                      }}
                    >
                      元の検査と根拠へ
                    </Button>
                  </article>
                ))}
              {rows.length > 50 && (
                <div>
                  <Button
                    variant="link"
                    isDisabled={!page}
                    onClick={() => setPage(page - 1)}
                  >
                    前の 50 件
                  </Button>
                  <Button
                    variant="link"
                    isDisabled={(page + 1) * 50 >= rows.length}
                    onClick={() => setPage(page + 1)}
                  >
                    次の 50 件
                  </Button>
                </div>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

function RuleDetails({
  r,
  dialog,
  close,
}: {
  r: any;
  dialog: React.RefObject<HTMLDialogElement>;
  close: () => void;
}) {
  return (
    <dialog
      ref={dialog}
      className="rule-detail"
      aria-label="条件・対象・変更履歴"
      onClose={close}
    >
      <Button variant="secondary" onClick={() => dialog.current?.close()}>
        閉じる
      </Button>
      <Title headingLevel="h3">条件・対象・変更履歴</Title>
      <p>
        ルール ID　{r.id} ／ {labels[r.status]} ／ 版 {r.version}
      </p>
      {!r.eligible && r.status === "active" && (
        <p>登録者の権限を再確認してください。適用を保留します。</p>
      )}
      {r.status === "suspended" && <p>復元後の再確認が必要です。</p>}
      <Policy p={r.policy} />
      {r.history.map((v: any) => (
        <p key={v.version}>
          版 {v.version} ／ {stamp(v.stamp)} ／ {v.username || "システム"} ／{" "}
          {labels[v.action]} ／ {v.reason} ／ 保持中の実績 {v.matches} 事象
        </p>
      ))}
    </dialog>
  );
}
