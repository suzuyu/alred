import React, { useEffect, useState } from "react";
import { Button, Alert } from "@patternfly/react-core";

import { LabNetworkPreview } from "./LabNetworkPreview";
import { networkInput } from "./LabNetworkInput";
import type { APIError } from "./api-response";
import type { Server } from "./ClabServers";

type Request = (path: string) => Promise<any>;
type Profile = {
  external_access?: boolean;
  server_revision: number;
  server: string;
  network: string;
  domain: string;
  subnet: string;
  address: string;
  gateway: string;
  dynamic: string;
  bridge: string;
  docker_id: string;
  revision: number;
  pools: string[][];
  exclude: string[];
};
type Option = {
  server_name: string;
  profile: Profile;
  free: string[];
  current: Record<string, string>;
};
type Addresses = Record<string, string>;
const path = "admin/clab-networks";
const candidates = (info: any) => [
  ...(info?.networks || []),
  ...(info?.automatic || []),
];
const fields: React.CSSProperties = {
  display: "grid",
  gridTemplateColumns: "repeat(auto-fit,minmax(min(100%,16rem),1fr))",
  gap: "1rem",
};
const field: React.CSSProperties = {
  display: "grid",
  gap: 6,
  alignContent: "start",
};
const input: React.CSSProperties = {
  minWidth: 0,
  padding: "0.45rem",
  width: "100%",
};

function NetworkField({
  label,
  hint,
  error,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  hint: string;
  error?: string;
}) {
  const id = React.useId();
  return (
    <div style={field}>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        style={
          error
            ? {
                ...input,
                borderColor:
                  "var(--pf-t--global--text--color--status--danger--default, #b1380b)",
              }
            : input
        }
        aria-invalid={!!error}
        aria-describedby={error ? id + "-error" : id + "-hint"}
        {...props}
      />
      <small
        id={id + "-error"}
        aria-live="polite"
        style={{
          color:
            "var(--pf-t--global--text--color--status--danger--default, #b1380b)",
        }}
      >
        {error}
      </small>
      <small id={id + "-hint"}>{hint}</small>
    </div>
  );
}

export function networkStatus(item: any) {
  const probe = item.latest;
  if (!item.server.enabled) return "管理網の利用停止中";
  if (!probe || probe.revision !== item.server.revision)
    return "管理網は未取得";
  if (probe.state === "RUNNING") return "管理網を取得中";
  const info = probe.result?.management_networks;
  if (
    !item.environment_confirmed ||
    info?.status === "unknown" ||
    info?.status === "docker_unknown"
  )
    return "管理網の情報を確認できません";
  if (!info?.status) return "管理網は未取得";
  if (info.status === "no_bridge") return "外部 Bridge なし";
  return "管理網の候補 " + candidates(info).length + " 件";
}

export function ServerNetworks({
  item,
  refresh,
  id,
  get,
  change,
  close,
}: {
  item?: { server: Server; latest?: any };
  refresh: (server: Server) => void;
  id: string;
  get: Request;
  change: (path: string, body: object, revision: number) => Promise<any>;
  close: () => void;
}) {
  const [data, set] = useState<any>(),
    [error, fail] = useState(""),
    [message, notify] = useState(""),
    [index, choose] = useState(""),
    [domain, setDomain] = useState(""),
    [ranges, setRanges] = useState(""),
    [excluded, exclude] = useState(""),
    [gateway, setGateway] = useState(""),
    [dynamic, setDynamic] = useState(""),
    [approved, approve] = useState(false),
    [allowExternal, setAllowExternal] = useState(false),
    [password, reauth] = useState(""),
    [reason, why] = useState(""),
    [busy, lock] = useState(false),
    [release, setRelease] = useState<any>();
  function select(d: any, i: string) {
    fail("");
    approve(false);
    choose(i);
    const n = candidates(d.discovery)[Number(i || -1)],
      p = d.profiles.find((v: Profile) => v.network === n?.network);
    setAllowExternal(p ? p.external_access === true : !!n);
    setDynamic(n?.dynamic || p?.dynamic || "");
    setDomain(p?.domain || "");
    setGateway(n?.gateway || p?.gateway || "");
    setRanges(p?.pools.map((a: string[]) => a.join("-")).join(", ") || "");
    exclude(p?.exclude.join(", ") || "");
    setRelease(undefined);
    reauth("");
    why("");
  }
  async function load() {
    try {
      const d = await get(path + "?server=" + encodeURIComponent(id));
      set(d);
      select(d, candidates(d.discovery).length === 1 ? "0" : "");
    } catch (e) {
      fail((e as Error).message);
    }
  }
  useEffect(() => {
    document.getElementById("network-settings")?.focus();
    void load();
  }, [id]);
  const info = data?.discovery,
    choices = candidates(info),
    n = choices[Number(index || -1)],
    auto = n?.docker_id === "auto",
    p = data?.profiles.find((v: Profile) => v.network === n?.network);
  const review = !release && p?.reservations?.some((r: any) =>
    r.server === id && r.network === n.network) ? p.access_review : undefined;
  const rebind = !!review && p.server_revision !== data.revision;
  const draft = React.useMemo(
    () =>
      n && !release
        ? networkInput(
            n,
            domain.trim(),
            gateway.trim(),
            dynamic.trim(),
            ranges,
            excluded,
          )
        : undefined,
    [n, release, domain, gateway, dynamic, ranges, excluded],
  );
  const disabled =
    busy ||
    !reason.trim() ||
    !password ||
    (release
      ? !release.confirmed
      : review ? !review.confirmation || !approved || (!rebind && allowExternal === !!p.external_access)
      : !draft ||
        !domain.trim() ||
        !gateway.trim() ||
        !ranges.trim() ||
        !dynamic.trim() ||
        Object.keys(draft.errors).length > 0);
  async function save() {
    if (disabled || (!release && !review && !draft)) return;
    lock(true);
    notify("");
    fail("");
    try {
      const values = review ? {
        network: n.network, ...(!rebind ? { external_access: allowExternal } : {}),
        confirmation: review.confirmation, confirmed: approved,
      } : !draft
        ? release
        : {
            network: n.network,
            docker_id: n.docker_id,
            external_access: allowExternal,
            ...(auto ? { dynamic: dynamic.trim() } : {}),
            revision: p?.revision || 0,
            domain: domain.trim(),
            gateway: gateway.trim(),
            pools: draft.pools,
            exclude: draft.exclude,
          };
      await change(
        path,
        {
          server: id,
          current_password: password,
          reason,
          revision: data.revision,
          data: values,
          release: !!release,
          ...(rebind ? {rebind_server: true} : review ? {access_only: true} : {}),
        },
        data.revision,
      );
      notify(
        release
          ? "予約を解放しました。"
          : rebind ? "固定 IP を維持して管理網を現在の登録に関連付けました。ラボ一覧を更新し、同じ世代の転送先と配置を確認してください。"
          : review ? "固定 IP を維持して自動許可を変更しました。ラボ一覧で対象の各ラボを再生成してください。"
          : "管理網を保存しました。ラボ作成時に選択できます。",
      );
      await load();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      reauth("");
      lock(false);
    }
  }
  return (
    <section
      id="network-settings"
      tabIndex={-1}
      className="usage-panel"
      style={{ maxWidth: "72rem", overflowWrap: "anywhere" }}
    >
      <h2>{id} の管理ネットワーク</h2>
      <p>
        ラボごとに隔離または外部接続を選べます。既定は隔離です。ここで保存してもサーバーのネットワーク設定は変更しません。
      </p>
      {item && (
        <div className="lab-actions">
          <Button
            variant={choices.length ? "secondary" : "primary"}
            isDisabled={
              busy || !item.server.enabled || item.latest?.state === "RUNNING"
            }
            onClick={() => refresh(item.server)}
          >
            サーバー状態を再取得
          </Button>
          <small>
            {networkStatus(item)}　
            {item.latest?.revision === item.server.revision &&
              item.latest?.result?.completed_at &&
              "前回の診断 " +
                new Date(item.latest.result.completed_at).toLocaleString(
                  "ja-JP",
                )}
          </small>
        </div>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      {info?.refresh_after_deploy && (
        <Alert isInline variant="info" title="初回起動で共有網を確認しました">
          設定を変更する場合は「サーバー状態を再取得」を押してください。
        </Alert>
      )}
      {data?.profiles.map((v: any) => (
        <details key={v.network}>
          <summary>
            {v.network} ／ {v.bridge} ／ {v.subnet}　
            {v.free_confirmed ? "空き " + v.free + " 件" : "空き未確認"}
            ・同じ管理網の予約 {v.reservations.length} 件
          </summary>
          <p>
            外部通信の自動許可 {v.external_access ? "オン" : v.external_access === false ? "オフ" : "オフ（旧登録・未設定）"} ／ 動的範囲 {v.dynamic}　
            {v.bound_id === "auto"
              ? "初回起動時に作成予定"
              : "登録済みの共有網を再利用"}
          </p>
          <p>
            固定範囲 {v.pools.map((r: string[]) => r.join(" – ")).join(", ")}
            　除外 {v.exclude.join(", ") || "なし"}
          </p>
          <p>
            保護対象　Bridge {v.address} ／ Gateway {v.gateway}
          </p>
          <Reservations
            profile={v}
            select={(group) => {
              reauth("");
              why("");
              setRelease({
                project: group[0].project,
                lab: group[0].lab,
                confirmed: false,
                assignments: Object.fromEntries(
                  group.map((r) => [r.hostname, r.ip]),
                ),
              });
            }}
          />
        </details>
      ))}
      {info?.refresh_after_deploy &&
      !choices.length &&
      !release ? null : data &&
        !release &&
        (!data.confirmed || !choices.length) ? (
        <>
          {info.candidates?.map((c: any) => (
            <p key={c.address}>
              {c.bridge} ／ {c.subnet} ／ 上流 Gateway {c.gateway || "未検出"}
            </p>
          ))}
          <Alert
            isInline
            variant="info"
            title={
              !data.confirmed || !info.status
                ? "「サーバー状態を再取得」で Bridge と管理網を検出してください。"
                : info.status === "no_bridge"
                  ? "外部接続用の Bridge が見つかりません。"
                  : info.status === "docker_unknown"
                    ? "Docker Network を照会できません。"
                    : "外部管理網の候補を確定できません。"
            }
          >
            外向きポートのある Bridge と IPv4、Docker
            の照会権限、既存網との重複を確認し、
            運用ユーザーで状態を再取得してください。Docker Network
            の事前作成は不要です。
          </Alert>
        </>
      ) : (
        data && (
          <fieldset
            disabled={busy}
            onChange={() => {
              fail("");
              notify("");
            }}
          >
            {release ? (
              <>
                <p>
                  Project {release.project} ／ {release.lab} の固定 IP
                  をすべて解放します。
                  {Object.values(release.assignments).join(", ")}
                </p>
                <label>
                  <input
                    type="checkbox"
                    checked={release.confirmed}
                    onChange={(e) =>
                      setRelease({ ...release, confirmed: e.target.checked })
                    }
                  />
                  ラボを撤去し、これらの IP が未使用であることを確認しました
                </label>
                <Button variant="link" onClick={() => select(data, index)}>
                  キャンセル
                </Button>
              </>
            ) : (
              <>
                <label style={field}>
                  外部接続に使う Bridge
                  <select
                    style={input}
                    value={index}
                    onChange={(e) => select(data, e.target.value)}
                  >
                    <option value="">選択してください</option>
                    {choices.map((v: Profile, i: number) => (
                      <option key={v.network} value={i}>
                        {v.bridge} ／ {v.subnet} ／{" "}
                        {v.docker_id === "auto"
                          ? "初回起動時に作成"
                          : "既存を再利用"}
                      </option>
                    ))}
                  </select>
                </label>
                {n && (
                  <>
                    <p>Docker Network　{n.network}</p>
                    <label>
                      <input type="checkbox" checked={allowExternal}
                        disabled={rebind || (!!review && !review.confirmation)}
                        onChange={e=>{approve(false); reauth(""); setAllowExternal(e.target.checked)}} />
                      Containerlab による外部通信の自動許可
                    </label>
                    <p>{allowExternal
                      ? "起動時に管理網への通信を許可するルールを追加します。SSH 以外も対象です。管理回線と Bridge を共用する場合は影響を確認し、初期認証のまま利用する場合は接続元を制限してください。"
                      : "Containerlab による許可ルールの追加を止めます。既存の通信許可は残ります。"}</p>
                    {rebind && (
                      <Alert isInline variant="warning" title={"実行サーバーの登録が変わりました（revision " + p.server_revision + " → " + data.revision + "）"}>
                        {review.reason ? <p>{review.reason}</p> : <>
                          <p>前回と今回の診断で Docker と管理網が一致しました。予約 {review.leases} 件（{review.projects} Project ／ {review.labs} ラボ）と通信許可を維持します。実行先の設定変更や起動は行いません。</p>
                          <label><input type="checkbox" checked={approved} onChange={e=>approve(e.target.checked)} />
                            対象のラボが稼働していないことと、同じ実行先であることを確認しました</label>
                        </>}
                      </Alert>
                    )}
                    {review && !rebind && <>
                      <p>予約中は自動許可だけ変更できます。Bridge、IP 範囲、固定 IP は維持します。</p>
                      {review.reason ? <Alert isInline variant="warning" title={review.reason} /> : <>
                        <p>影響範囲　{review.projects} Project ／ {review.labs} ラボ ／ 固定 IP {review.leases} 件</p>
                        <p>登録値　{p.external_access ? "オン" : "オフ"} → {allowExternal ? "オン" : "オフ"}　
                          変更後は各ラボの再生成が必要です。保存時に実行サーバーの設定は変わりません。</p>
                        <label><input type="checkbox" checked={approved}
                          disabled={allowExternal === !!p.external_access}
                          onChange={e=>approve(e.target.checked)} />
                          共有先への影響と接続元の制限を確認しました</label>
                      </>}
                    </>}
                    <fieldset disabled={!!review} style={{border:0, minWidth:0, padding:0}}>
                    <p>
                      <strong>保護対象 IP</strong>　Bridge IP {n.address} ／
                      上流 Gateway {gateway.trim() || "未入力"}
                      <br />
                      Docker 動的範囲と固定 IP 範囲には含められません。
                    </p>
                    {auto && (
                      <Alert
                        isInline
                        variant="warning"
                        title="Docker Network の事前作成は不要です"
                      >
                        初めて外部接続でラボや試験を起動するときに Containerlab
                        が作成し、撤去後も共有します。 SSH と共用する Bridge
                        では通信が途切れるおそれがあります。起動前に管理回線への影響を確認してください。
                      </Alert>
                    )}
                    <div
                      style={{
                        ...fields,
                        gridTemplateColumns:
                          "repeat(auto-fit, minmax(min(100%, 24rem), 1fr))",
                      }}
                    >
                      <NetworkField
                        label="管理網 ID（同じセグメントで共通）"
                        error={draft?.errors.domain}
                        value={domain}
                        hint="例　lab-mgmt"
                        onChange={(e) => setDomain(e.target.value)}
                      />

                      <NetworkField
                        label="上流 Gateway"
                        error={draft?.errors.gateway}
                        hint={
                          n.gateway
                            ? "自動検出した上流 Gateway を使います。"
                            : "例　192.0.2.254　管理網内のアドレスを指定します。"
                        }
                        readOnly={!!n.gateway}
                        value={gateway}
                        onChange={(e) => setGateway(e.target.value)}
                      />

                      <NetworkField
                        label="Docker 動的範囲（CIDR）"
                        error={draft?.errors.dynamic}
                        value={dynamic}
                        readOnly={!auto}
                        hint={
                          auto
                            ? "例　192.0.2.208/29　固定 IP 範囲と分けます。"
                            : "既存の Docker Network の IPRange を使います。"
                        }
                        onChange={(e) => setDynamic(e.target.value)}
                      />

                      <NetworkField
                        label="固定 IP 範囲（開始-終了、カンマ区切り）"
                        error={draft?.errors.pools}
                        hint="例　192.0.2.216-192.0.2.223　終了 IP も省略せず入力します。"
                        value={ranges}
                        onChange={(e) => setRanges(e.target.value)}
                      />

                      <NetworkField
                        label="除外 IP（任意、カンマ区切り）"
                        hint="例　192.0.2.220,192.0.2.223　複数の IP はカンマで区切ります。"
                        error={draft?.errors.exclude}
                        value={excluded}
                        onChange={(e) => exclude(e.target.value)}
                      />
                    </div>
                    {draft?.preview && (
                      <LabNetworkPreview
                        key={[
                          n.network,
                          n.subnet,
                          draft.preview.conflict,
                          draft.preview.start,
                        ].join("/")}
                        model={draft.preview}
                        reservations={
                          p?.domain === domain.trim()
                            ? p?.reservations
                            : undefined
                        }
                        incomplete={
                          !gateway.trim() ||
                          !dynamic.trim() ||
                          !ranges.trim() ||
                          Object.keys(draft.errors).length > 0
                        }
                      />
                    )}
                    </fieldset>
                  </>
                )}
              </>
            )}
            {(release || n) && (
              <>
                <div style={fields}>
                  <label style={field}>
                    ログイン中の Alred 管理者のパスワード
                    <input
                      style={input}
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => reauth(e.target.value)}
                    />
                  </label>
                  <label style={field}>
                    管理網の変更理由
                    <input
                      style={input}
                      value={reason}
                      onChange={(e) => why(e.target.value)}
                    />
                  </label>
                </div>
                <Button
                  variant={release ? "danger" : "primary"}
                  isDisabled={disabled}
                  onClick={save}
                >
                  {release ? "確認した予約を解放" : rebind ? "固定 IP を維持して実行環境を再照合" : review ? "固定 IP を維持して自動許可を変更" : "管理ネットワークを保存"}
                </Button>
              </>
            )}
          </fieldset>
        )
      )}
      <Button variant="link" isDisabled={busy} onClick={close}>
        管理ネットワークを閉じる
      </Button>
    </section>
  );
}

type Choice = { server: string; network: string };
type Snapshot = {
  scope: string;
  items: Option[];
  error?: boolean;
  busy?: boolean;
  waiting?: boolean;
  unavailable?: boolean;
};
const emptyChoice: Choice = { server: "", network: "" };

function single(items: Option[], server = ""): Choice {
  const names = new Set(items.map((o) => o.profile.server));
  const selected = server || (names.size === 1 ? items[0].profile.server : "");
  const rows = items.filter((o) => o.profile.server === selected);
  return {
    server: selected,
    network: rows.length === 1 ? rows[0].profile.network : "",
  };
}

function allocation(target: Option, hosts: string[], manual: Addresses) {
  const assignments: Addresses = { ...target.current };
  const missing = Object.keys(target.current).some((h) => !hosts.includes(h));
  for (const h of hosts)
    if (manual[h] && !assignments[h]) assignments[h] = manual[h];
  const used = new Set(Object.values(assignments));
  const free = target.free.filter((ip) => !used.has(ip));
  let n = 0;
  for (const h of [...hosts].sort())
    if (!assignments[h]) assignments[h] = free[n++] || "";
  const needed = hosts.filter((h) => !target.current[h]).length;
  const valid = hosts.every(
    (h) =>
      assignments[h] &&
      (target.current[h] === assignments[h] ||
        target.free.includes(assignments[h])),
  );
  const protectedIP = [target.profile.address, target.profile.gateway].find(
    (ip) => ip && hosts.some((h) => assignments[h] === ip),
  );
  const error = protectedIP
    ? protectedIP +
      " は保護対象 IP です。Bridge IP と上流 Gateway は機器に割り当てられません。"
    : missing
      ? "予約済みの機器が構成から外れています。生成対象と予約を確認してください。"
      : !hosts.length
        ? "生成する機器を選択してください。"
        : needed > target.free.length
          ? "固定 IP が不足しています。必要な数は " +
            needed +
            " 件、空きは " +
            target.free.length +
            " 件です。"
          : !valid || new Set(Object.values(assignments)).size !== hosts.length
            ? "固定 IP の範囲、空きと重複を確認してください。"
            : "";
  return { assignments, error };
}

export function useManagement(
  request: Request,
  project: string,
  lab: string,
  hosts: string[],
  disabled: boolean,
  invalidate: () => void,
  yaml: boolean,
  updating: boolean,
) {
  const [snapshot, setSnapshot] = useState<Snapshot>(),
    [choice, choose] = useState<Choice | null>(null),
    [manual, edit] = useState<Addresses>({}),
    [version, refresh] = useState(0);
  const identity = JSON.stringify([project, lab]);
  const scope = JSON.stringify([identity, version]);
  const pendingManual = React.useRef<Addresses>();
  const previous = React.useRef(identity);
  const explicitProject = React.useRef("");
  const validLab = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(lab);
  useEffect(() => {
    let current = true;
    setSnapshot(undefined);
    const switched = previous.current !== identity;
    if (switched) {
      previous.current = identity;
      pendingManual.current = undefined;
      edit({});
      choose(explicitProject.current === project ? emptyChoice : null);
    }
    if (!validLab || !project) return;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    function readCandidates(retry: boolean) {
      request(
        "projects/" + project + "/lab-networks?lab=" + encodeURIComponent(lab),
      )
        .then((r) => {
          if (!current) return;
          const items: Option[] = r.items;
          const saved = items.find((o) => Object.keys(o.current).length);
          if (saved || r.reservation_unavailable) {
            choose(
              saved
                ? {
                    server: saved.profile.server,
                    network: saved.profile.network,
                  }
                : emptyChoice,
            );
            edit(pendingManual.current ?? {});
          }
          pendingManual.current = undefined;
          if (
            !saved &&
            !r.reservation_unavailable &&
            explicitProject.current === project
          ) {
            choose((old) => (old && !old.server ? single(items) : old));
          }
          setSnapshot({ scope, items, unavailable: r.reservation_unavailable });
        })
        .catch((e: APIError) => {
          if (!current) return;
          const busy =
            e?.status === 503 &&
            e.code === "WEBUI_STORAGE_UNAVAILABLE" &&
            e.retryAfter === "1";
          if (busy && retry) {
            setSnapshot({ scope, items: [], waiting: true });
            retryTimer = setTimeout(() => readCandidates(false), 1000);
            return;
          }
          setSnapshot({ scope, items: [], error: true, busy });
        });
    }
    const timer = setTimeout(() => readCandidates(true), 250);
    return () => {
      current = false;
      clearTimeout(retryTimer);
      clearTimeout(timer);
    };
  }, [identity, scope]);

  const waiting = snapshot?.scope === scope && snapshot.waiting;
  const data = !waiting && snapshot?.scope === scope ? snapshot : undefined;
  const items = data?.items || [];
  const reserved = items.some((o) => Object.keys(o.current).length);
  const servers = new Map(items.map((o) => [o.profile.server, o.server_name]));
  const networks = items.filter((o) => o.profile.server === choice?.server);
  const target = networks.find((o) => o.profile.network === choice?.network);
  const result = target ? allocation(target, hosts, manual) : undefined;
  const external = choice !== null;
  function guidance() {
    if (!validLab)
      return "Lab ID を英数字で始まる 64 文字以内の英数字・ハイフン・下線で入力してください。";
    if (waiting)
      return "管理データが使用中です。1 秒後に管理網と予約を 1 回だけ再取得します。";
    if (data?.busy)
      return "管理データが使用中で、予約を確認できません。少し待って「管理網と空きを再取得」を押してください。生成計画は再送しません。";
    if (!data) return "管理網と既存の予約を確認しています…";
    if (data.error)
      return "管理網と予約を取得できません。Project の権限と接続状態を確認し、再取得してください。";
    if (data.unavailable)
      return "このラボの予約先が利用できません。管理者に Project の利用許可とサーバーの診断結果の確認を依頼してください。";
    if (!choice) return "";
    if (!items.length)
      return "利用できる外部管理網がありません。「Containerlab 実行サーバー」の「管理ネットワーク」で登録・診断と Project の利用許可を確認してください。";
    if (
      (choice.server && !servers.has(choice.server)) ||
      (choice.network && !target)
    )
      return "選択した管理網が利用できなくなりました。実行サーバーと管理網を選び直してください。";
    if (!choice.server) return "実行サーバーを選択してください。";
    if (!target) return "管理網を選択してください。";
    return result?.error || "";
  }
  const message = guidance();
  function change(next: Choice | null) {
    explicitProject.current = next ? project : "";
    invalidate();
    edit({});
    choose(next);
  }
  return {
    external,
    draft: target ? {
      server: target.profile.server, network: target.profile.network,
      revision: target.profile.revision, server_revision: target.profile.server_revision, manual,
    } : null,
    restore(id: string, saved: (Choice & {manual: Addresses}) | null) {
      previous.current = JSON.stringify([project,id]);
      explicitProject.current = saved ? project : "";
      choose(saved ? {server:saved.server, network:saved.network} : null);
      pendingManual.current = saved?.manual;
      edit(saved?.manual ?? {});
      refresh(v=>v+1);
    },
    selection:
      target && result
        ? { profile: target.profile, assignments: result.assignments }
        : undefined,
    blocked: !!message,
    reloadReservations: () => refresh((v) => v + 1),
    view: (
      <fieldset
        disabled={disabled}
        style={{
          minWidth: 0,
          overflowWrap: "anywhere",
          display: "grid",
          gap: "0.75rem",
          padding: "1rem",
        }}
      >
        <legend>管理ネットワーク</legend>
        <div style={fields}>
          <label style={field}>
            ラボの管理方式
            <select
              style={input}
              value={external ? "external" : ""}
              disabled={!data || data.error || reserved || data.unavailable}
              onChange={(e) => change(e.target.value ? single(items) : null)}
            >
              <option value="">隔離（既定）</option>
              <option value="external" disabled={!data || data.error}>
                外部接続
              </option>
            </select>
          </label>
          {external && !!items.length && (
            <>
              <label style={field}>
                管理網の実行サーバー
                <select
                  style={input}
                  value={servers.has(choice.server) ? choice.server : ""}
                  disabled={reserved}
                  onChange={(e) =>
                    change(
                      e.target.value
                        ? single(items, e.target.value)
                        : emptyChoice,
                    )
                  }
                >
                  <option value="">選択してください</option>
                  {[...servers].map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}（{id}）
                    </option>
                  ))}
                </select>
              </label>
              <label style={field}>
                使用する管理網
                <select
                  style={input}
                  value={target?.profile.network || ""}
                  disabled={reserved || !networks.length}
                  onChange={(e) =>
                    change({ server: choice.server, network: e.target.value })
                  }
                >
                  <option value="">選択してください</option>
                  {networks.map((o) => (
                    <option key={o.profile.network} value={o.profile.network}>
                      {o.profile.network} ／ {o.profile.subnet} ／ 空き{" "}
                      {o.free.length} 件
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
        </div>
        {reserved && target && (
          <p role="status">
            Lab ID「{lab}」は外部管理 IP を {Object.keys(target.current).length} 台分予約済みのため、管理方式・実行サーバー・管理網は固定されています。
            {!updating && "予約を残して隔離で試すには、未使用の Lab ID に変更し、予約の確認後に「隔離（既定）」を選んでください。"}
            予約は管理者が「Containerlab 実行サーバー」の「管理ネットワーク」で確認できます。
          </p>
        )}
        {!external && data && !data.error && (
          <p>
            隔離ラボ内で使う管理網です。実行サーバーは後で選べます。
            {yaml
              ? "下の変換設定 YAML の spec.management.ipv4_subnet を使います。"
              : "下の Lab 管理 IPv4 subnet を指定してください。"}
          </p>
        )}
        {target && result && (
          <>
            <strong>
              実行サーバーの登録値を使用します
              {yaml && "（YAML の spec.management を置き換えます）"}
            </strong>
            <p>
              予約を維持 {hosts.filter((h) => target.current[h]).length} 台 ／
              新規割当予定 {hosts.filter((h) => !target.current[h]).length} 台
            </p>
            {Object.keys(target.current).some((h) => !hosts.includes(h)) && (
              <p>
                構成から外れた機器（予約は維持）　
                {Object.keys(target.current)
                  .filter((h) => !hosts.includes(h))
                  .join("、")}
              </p>
            )}
            <dl style={fields}>
              {[
                ["Bridge", target.profile.bridge],
                ["外部通信の自動許可", target.profile.external_access ? "オン（SSH 以外も対象）" : target.profile.external_access === false ? "オフ" : "オフ（旧登録・未設定）"],
                ["生成 YAML の external-access", String(target.profile.external_access === true)],
                ["設定元", target.profile.network + " ／ revision " + target.profile.revision],
                ["IPv4 subnet", target.profile.subnet],
                ["上流 Gateway", target.profile.gateway],
                ["Docker 動的範囲", target.profile.dynamic],
                [
                  "固定 IP 範囲",
                  target.profile.pools.map((r) => r.join(" ～ ")).join("、"),
                ],
                [
                  "固定 IP の空き",
                  target.free.length + " 件（予約・除外分を除く）",
                ],
              ].map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>
                    <strong>{value}</strong>
                  </dd>
                </div>
              ))}
            </dl>
            <p>
              外部管理網から機器に接続できる設定です。管理回線と共用する場合は起動前に影響を確認してください。
              {target.profile.docker_id === "auto" &&
                "初回起動時に Containerlab が共有網を作成し、撤去後も再利用します。"}
            </p>
            <p>
              {target.profile.external_access && <>起動前に共有 Bridge への影響と初期認証で接続できる範囲を確認してください。<br /></>}
              保護対象 IP　Bridge IP {target.profile.address} ／ 上流 Gateway{" "}
              {target.profile.gateway} は機器に割り当てられません。
            </p>
            <strong>機器ごとの管理 IP</strong>
            <p>
              {reserved
                ? "予約済みの機器の管理 IP と管理網は変更できません。"
                : "空欄は自動割り当てです。"}
              生成計画の受付時に固定 IP
              を予約し、ラボ撤去後も管理者が解放するまで維持します。
            </p>
            <div
              style={{
                ...fields,
                maxWidth: hosts.length === 1 ? "26rem" : "100%",
              }}
            >
              {hosts.map((h) => (
                <label key={h} style={field}>
                  {h} の管理 IP
                  <input
                    style={input}
                    aria-label={h + " の管理 IP"}
                    readOnly={!!target.current[h]}
                    placeholder={result.assignments[h] || "空きなし"}
                    value={target.current[h] || manual[h] || ""}
                    onChange={(e) => {
                      invalidate();
                      edit({ ...manual, [h]: e.target.value.trim() });
                    }}
                  />
                  {target.current[h]
                    ? "予約済み"
                    : manual[h]
                      ? "手動指定"
                      : result.assignments[h]
                        ? "自動割り当て"
                        : "空きなし"}
                </label>
              ))}
            </div>
          </>
        )}
        {message && (
          <p
            role={
              data?.error || data?.unavailable || result?.error
                ? "alert"
                : "status"
            }
          >
            {message}
          </p>
        )}
        <div>
          <Button
            variant="link"
            isDisabled={disabled || !data}
            onClick={() => {
              invalidate();
              refresh((v) => v + 1);
            }}
          >
            管理網と空きを再取得
          </Button>
        </div>
      </fieldset>
    ),
  };
}

type Reservation = {
  ip: string;
  hostname: string;
  server: string;
  network: string;
  project: string;
  lab: string;
  observed: "used" | "absent" | "unknown";
  run_record: boolean;
  release_candidate: boolean;
};
function Reservations({
  profile,
  select,
}: {
  profile: Profile & { reservations: Reservation[] };
  select: (rows: Reservation[]) => void;
}) {
  const [query, filter] = useState("");
  const [status, choose] = useState("");
  const [page, go] = useState(0);
  const rows = profile.reservations;
  if (!rows.length) return null;
  const labels = {
    used: "使用を検出",
    absent: "使用未検出",
    unknown: "未確認",
  };
  const matches = rows.filter(
    (r) =>
      (!status || r.observed === status) &&
      [r.project, r.lab, r.hostname, r.ip, r.server]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const size = 20;
  const offset = Math.min(
    page,
    Math.max(0, Math.ceil(matches.length / size) - 1),
  );
  const visible = matches.slice(offset * size, (offset + 1) * size);
  return (
    <>
      <p>
        前回の診断との照合です。使用未検出でも予約は維持します。別サーバーの予約はそのサーバーで確認してください。
      </p>
      <label>
        予約を検索{" "}
        <input
          placeholder="Project・ラボ・機器・IP"
          type="search"
          value={query}
          onChange={(e) => {
            filter(e.target.value);
            go(0);
          }}
        />
      </label>
      <select
        aria-label="予約の照合結果"
        value={status}
        onChange={(e) => {
          choose(e.target.value);
          go(0);
        }}
      >
        <option value="">すべて</option>
        {Object.entries(labels).map(([k, v]) => (
          <option key={k} value={k}>
            {v}（{rows.filter((r) => r.observed === k).length} 件）
          </option>
        ))}
      </select>
      　該当 {matches.length} 件
      <div style={{ overflowX: "auto" }}>
        <table className="pf-v6-c-table pf-m-compact" aria-label="管理 IP 予約">
          <thead>
            <tr>
              {[
                "固定 IP",
                "機器",
                "サーバー",
                "Project ／ ラボ",
                "診断・記録",
                "操作",
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((r, i) => {
              const same = (a: Reservation) =>
                r.project === a.project &&
                r.lab === a.lab &&
                r.server === a.server &&
                r.network === a.network;
              return (
                <tr key={r.ip}>
                  <td>{r.ip}</td>
                  <td>{r.hostname}</td>
                  <td>{r.server}</td>
                  <td>
                    {r.project} ／ {r.lab}
                  </td>
                  <td>
                    {labels[r.observed] ?? "未確認"}
                    {r.run_record && "・未撤去の記録あり"}
                  </td>
                  <td>
                    {r.release_candidate && visible.findIndex(same) === i && (
                      <Button
                        variant="link"
                        onClick={() => select(rows.filter(same))}
                      >
                        このラボの予約を解放
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {matches.length > size && (
        <>
          <Button
            variant="link"
            isDisabled={!offset}
            onClick={() => go(offset - 1)}
          >
            前へ
          </Button>
          {offset + 1} / {Math.ceil(matches.length / size)}
          <Button
            variant="link"
            isDisabled={(offset + 1) * size >= matches.length}
            onClick={() => go(offset + 1)}
          >
            次へ
          </Button>
        </>
      )}
    </>
  );
}
