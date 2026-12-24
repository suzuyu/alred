import { useEffect, useRef, useState } from "react";
import { Alert, Button, Flex } from "@patternfly/react-core";

export const savedTypes = [
  ["related_config", "秘密値除去版の関連設定（対象ポートと共通設定）"],
  ["sanitized_config", "秘密値除去版の Config 全体"],
  ["sanitized_show", "秘密値除去版の show 出力（対応コマンド）"],
  ["sanitized_logging", "秘密値除去版の show logging"],
];
export const expanded = (key: string) => savedTypes.some(([k]) => k === key);
export function toggleMaterial(list: string[], key: string, checked: boolean) {
  const group = [
    ["port_config", "config", "sanitized_config", "related_config"],
    ["logging", "sanitized_logging"],
    ["show", "sanitized_show"],
  ].find((g) => g.includes(key)) ?? [key];
  return checked
    ? [...list.filter((k) => !group.includes(k)), key]
    : list.filter((k) => k !== key);
}

export function Suggestions({
  text,
  select,
}: {
  text: string;
  select: (keys: string[]) => void;
}) {
  const q = text.normalize("NFKC");
  const keys: string[] = [];
  if (/show +run|config|設定/i.test(q))
    keys.push(
      /全体|すべて|全文/.test(q) ? "sanitized_config" : "related_config",
    );
  if (/logging|ログ(?!イン)/i.test(q)) keys.push("sanitized_logging");
  if (/show +(?!run|logging|ログ)|インターフェース|エラー|カウンター/i.test(q))
    keys.push("sanitized_show");
  if (!keys.length) return null;
  return (
    <div>
      質問からの候補　
      {savedTypes
        .filter(([k]) => keys.includes(k))
        .map(([, label]) => label)
        .join(" ・ ")}
      <Button variant="link" onClick={() => select(keys)}>
        候補を選択
      </Button>
    </div>
  );
}

type Targets = {
  host: string;
  devices: { id: string; name: string; peer: boolean }[];
};
export function EvidenceDevices({
  path,
  api,
  ids,
  change,
  page,
  setPage,
}: {
  path: string;
  api: (path: string) => Promise<Targets>;
  ids: string[];
  change: (v: string[]) => void;
  page: number;
  setPage: (n: number) => void;
}) {
  const [data, set] = useState<Targets>();
  const [error, fail] = useState("");
  useEffect(() => {
    let live = true;
    api(path)
      .then((r) => {
        if (live) set(r);
      })
      .catch((e) => {
        if (live) fail(e.message);
      });
    return () => {
      live = false;
    };
  }, [path, api]);
  return (
    <div>
      <p>
        秘密値除去版には機器名、IP、構成情報や自由記述が残る場合があります。次の画面で必ず内容を確認してください。
      </p>
      {error ? (
        <Alert isInline variant="warning" title={error} />
      ) : data ? (
        <details open={ids.length > 0}>
          <summary>
            起点 {data.host} ・ 同じ Fabric の機器を追加（{ids.length} / 128
            台）
          </summary>
          <small>
            追加機器には秘密値除去版の選択だけを適用します。関連設定には対象ポートが必要です。LLDP
            は保存時の観測です。
          </small>
          {data.devices.map(({ id, name, peer }) => (
            <label key={id}>
              <input
                type="checkbox"
                checked={ids.includes(id)}
                disabled={!ids.includes(id) && ids.length >= 128}
                onChange={(e) =>
                  change(
                    e.target.checked
                      ? [...ids, id]
                      : ids.filter((k) => k !== id),
                  )
                }
              />{" "}
              {name}
              {peer ? "（LLDP 観測先）" : ""}
            </label>
          ))}
        </details>
      ) : (
        <p role="status">対象機器を確認中です。</p>
      )}
      <label>
        送信する部分{" "}
        <input
          type="number"
          min={1}
          max={10000}
          value={page}
          onChange={(e) =>
            setPage(
              Math.min(10000, Math.max(1, Math.trunc(Number(e.target.value)))),
            )
          }
        />
      </label>
      <small>
        大きな資料は分割します。確認画面で送信する部分を切り替えられます。
      </small>
    </div>
  );
}

export function EvidenceReview({
  meta,
  move,
}: {
  meta: {
    page: number;
    pages: number;
    bytes: number;
    missing: string[];
    problems?: Record<string, string>;
    investigation?: { scoped?: boolean };
  };
  move: (n: number) => void;
}) {
  return (
    <Alert
      isInline
      variant="warning"
      title={
        meta.investigation?.scoped
          ? `調査を許可する秘密値除去版（約 ${meta.bytes} バイト）`
          : `秘密値除去版　${meta.page} / ${meta.pages} 部分（約 ${meta.bytes} バイト）`
      }
    >
      <p>
        機器名、IP、構成情報、自由記述などを確認してください。
        {meta.pages > 1 &&
          "表示中の部分だけを送信します。他の部分は自動送信しません。"}
      </p>
      {meta.missing.length > 0 && (
        <details open={meta.missing.length <= 3}>
          <summary>送信できなかった資料（{meta.missing.length} 件）</summary>
          <ul>
            {meta.missing.map((k) => (
              <li key={k}>
                {k} ・ {meta.problems?.[k] ?? "取得不可・除去判定不可"}
              </li>
            ))}
          </ul>
        </details>
      )}
      <Flex spaceItems={{ default: "spaceItemsSm" }}>
        {meta.page > 1 && (
          <Button variant="secondary" onClick={() => move(meta.page - 1)}>
            前の部分を確認
          </Button>
        )}
        {meta.page < meta.pages && (
          <Button variant="secondary" onClick={() => move(meta.page + 1)}>
            次の部分を確認
          </Button>
        )}
      </Flex>
    </Alert>
  );
}

// Match the commands in the actual preview, including just the displayed slice.
// A selected file may be unavailable or be on another page.
export function MissingEvidence({
  text,
  data = {},
  eligible,
  level,
  maximum,
  legacy,
  sanitized,
  initial,
  busy,
  edit,
}: {
  text: string;
  data?: Record<string, unknown>;
  eligible: boolean;
  level: number;
  maximum: number;
  legacy: boolean;
  sanitized: boolean;
  initial: boolean;
  busy: boolean;
  edit: () => void;
}) {
  const q = text.normalize("NFKC");
  const commands = [
    ...Object.keys(data).filter((k) => k.startsWith("show ")),
    ...Object.keys(data["秘密値除去版"] ?? {}).map(
      (k) => k.split(" ／ ").at(-2) ?? "",
    ),
  ];
  const missing = [];
  if (/show +run|config/i.test(q) && !commands.includes("show running-config"))
    missing.push("Config（show run）");
  if (/logging|ログ(?!イン)/i.test(q) && !commands.includes("show logging"))
    missing.push("ログ（show logging）");
  if (
    /show/i.test(
      q.replace(/show +(?:run(?:ning-config)?|logging|ログ)/gi, ""),
    ) &&
    !commands.some(
      (k) =>
        k.startsWith("show ") &&
        !["show logging", "show running-config"].includes(k),
    )
  )
    missing.push("show 出力");
  if (!missing.length) return null;

  return (
    <Alert
      isInline
      variant="warning"
      title={
        commands.length
          ? "質問にある資料の一部を送信しません"
          : "今回は show 出力やログの抜粋を送信しません"
      }
    >
      <p>今回の送信対象に含まれない資料　{missing.join("、")}</p>
      {!eligible ? (
        <p>
          通常の「異常を調査」から直接選ぶには「IAM と管理」→「AI
          個別委任」で対象モデルの L4
          と秘密値除去版の追加を許可してください。抜粋だけを選ぶ場合は「Checklist
          を調査」で FAIL／WARN の 1 行を選び、「この行の原因を AI
          に質問」を開いてください。
        </p>
      ) : (
        <>
          <p>
            現在の開示範囲　
            {legacy ? "従来の Local（仮名・判定）" : "L" + level} ・{" "}
            {maximum ? "利用できる上限 L" + maximum : "利用できる追加開示なし"}
          </p>
          {maximum < 4 ? (
            <p>
              このモデルでは現在 L4 を選べません。「alred 設定」→「AI
              設定」でシステム・推論先・モデルの開示上限を、「IAM と管理」→「AI
              個別委任」で対象範囲とモデルの L4
              を確認してください。秘密値除去版には別途許可が必要です。
            </p>
          ) : (
            <>
              <p>
                {level !== 4
                  ? "L4 に切り替えると、実名・検査分類・測定値・インターフェースを含めます。"
                  : "実名・検査分類・測定値・インターフェースの選択を確認してください。"}
                「調査資料を追加」で必要な資料を選び、送信する部分を確認してください。
              </p>
              {initial && level !== 4 && (
                <p>
                  初回の L4
                  では定型質問を送信します。入力した自由文は送信しません。
                </p>
              )}
              {!sanitized && (
                <p>
                  現在は抜粋のみ選べます。秘密値除去版には「AI
                  個別委任」で対象モデルへの追加許可が必要です。
                </p>
              )}
              <Button variant="secondary" isDisabled={busy} onClick={edit}>
                {level === 4
                  ? "調査資料を選び直す"
                  : "L4 に切り替えて資料を選ぶ"}
              </Button>
            </>
          )}
        </>
      )}
    </Alert>
  );
}

type Device = {
  name: string;
  device: string;
  id: string;
  commands: string[];
  issues: string[];
  checks: string[];
  peers: string[];
  ospf_peers?: string[];
};

export function useCatalog(
  path: string,
  api: (path: string) => Promise<{ devices: Device[] }>,
) {
  const [state, set] = useState<{
    path: string;
    devices: Device[];
    error?: string;
    forbidden?: boolean;
  }>();
  const request = useRef(api);
  request.current = api;
  const [revision, reload] = useState(0);
  useEffect(() => {
    let active = true;
    set(undefined);
    if (!path) return;
    // The application recreates api on each render (including activity updates).
    // Refresh permission-sensitive data deliberately, without resetting the form.
    let loading = false;
    const read = async () => {
      if (loading) return;
      loading = true;
      try {
        const { devices } = await request.current(path);
        if (active) set({ path, devices });
      } catch (e: any) {
        if (active)
          set({
            path,
            devices: [],
            error: e.message,
            forbidden: e.status === 403,
          });
      } finally {
        loading = false;
      }
    };
    void read();
    const timer = window.setInterval(() => {
      if (!document.hidden) void read();
    }, 60000);
    window.addEventListener("focus", read);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", read);
    };
  }, [path, revision]);
  return state?.path === path
    ? { ...state, retry: () => reload((n) => n + 1) }
    : undefined;
}

const related: Record<string, RegExp> = {
  errors: /interface|lldp|port-channel/,
  utilization: /interface|port-channel|lldp/,
  ospf: /ospf|lldp|bfd/,
  bgp: /bgp|route summary/,
  evpn: /evpn|nve|bgp.*summary/,
  ntp: /ntp|route summary/,
  vpc: /vpc|port-channel|lldp/,
  lldp: /lldp|interface status/,
  environment: /environment|inventory|version/,
};

export function namedTargets(
  text: string,
  devices: Device[],
  fabrics: string[],
) {
  const tokens =
    text
      .normalize("NFKC")
      .toLowerCase()
      .match(/[a-z0-9_][a-z0-9_.-]*/g) ?? [];
  const names = new Set(tokens.map((v) => v.replace(/\.$/, "")));
  const matches = devices.filter((d) => names.has(d.name.toLowerCase()));
  const known = new Set(
    [...matches.map((d) => d.name), ...fabrics].map((v) => v.toLowerCase()),
  );
  const unresolved = [...names].some(
    (v) =>
      !known.has(v) &&
      /[a-z][\w.-]*\d|[a-z]+-[a-z]+/.test(v) &&
      !["running-config", "port-channel", "peer-status", "non-zero"].includes(
        v,
      ),
  );
  if (
    unresolved ||
    new Set(matches.map((d) => d.name.toLowerCase())).size !== matches.length
  )
    return [];
  return matches.map((d) => d.device);
}

export function planEvidence(
  text: string,
  focus: string,
  devices: Device[],
  ids: string[],
  extra: string[],
  supplements: Device[] = [],
) {
  const origins = devices.filter((d) => ids.includes(d.device));
  const peers = new Set(origins.flatMap((d) => d.peers));
  const picked = devices.filter(
    (d) => ids.includes(d.device) || extra.includes(d.id),
  );
  picked.push(...supplements);
  const all = [...new Set(picked.flatMap((d) => d.commands))].sort();
  const show = all.filter(
    (c) => c !== "show logging" && c !== "show running-config",
  );
  const q = text.normalize("NFKC").toLowerCase();
  const commands = show.filter(
    (c) =>
      related[focus]?.test(c) ||
      q.includes(c) ||
      (!focus && /show|出力/.test(q) && !/show +(run|logging)/.test(q)),
  );
  const keys = [];
  if (all.includes("show logging") && (focus || /ログ(?!イン)|logging/.test(q)))
    keys.push("sanitized_logging");
  if (commands.length) keys.push("sanitized_show");
  if (
    all.includes("show running-config") &&
    ([
      "errors",
      "ospf",
      "utilization",
      "lldp",
      "evpn",
      "bgp",
      "ntp",
      "vpc",
    ].includes(focus) ||
      /設定|config|show +run/.test(q))
  )
    keys.push("related_config");
  if (keys.length && focus === "errors") keys.push("counters");
  const additional = devices.filter((d) => extra.includes(d.id));
  // A missing link points at a particular port. Don't suggest every
  // neighbour of the device for a short follow-up such as "再調査してください".
  const observed = /対向|両端|接続先|相手機器/.test(q)
    ? peers
    : new Set<string>();
  const portPeers =
    focus === "ospf" ? origins.flatMap((d) => d.ospf_peers ?? []) : [];
  const wanted = portPeers.length ? new Set(portPeers) : observed;
  const unselected = devices.filter(
    (d) => wanted.has(d.name) && !picked.includes(d),
  );
  return {
    origins,
    peers,
    picked,
    all,
    show,
    commands,
    keys,
    additional,
    supplements,
    unselected,
  };
}

export function InvestigationScope({
  plan,
  add,
  busy,
  answered,
}: {
  plan: ReturnType<typeof planEvidence>;
  add: (id: string) => void;
  busy: boolean;
  answered: boolean;
}) {
  const names = (items: Device[]) =>
    items.map((d) => d.name).join("、") || "なし";
  const full = plan.additional.length + plan.supplements.length >= 128;
  return (
    <section aria-label="段階調査の機器">
      <p>
        調査対象　{names(plan.origins)}
        <br />
        追加機器　{names(plan.additional)}
        <br />
        別の保存結果から補足　{names(plan.supplements)}
      </p>
      {!!plan.unselected.length && (
        <Alert
          isInline
          variant="warning"
          title="調査範囲に含まれていない対向候補があります"
        >
          <p>
            同じ保存結果の LLDP
            観測先です。選択外の機器は「取得不可」の件数に含まれません。
          </p>
          {plan.unselected.map((d) => (
            <Button
              key={d.id}
              variant="link"
              isDisabled={busy || full}
              onClick={() => add(d.id)}
            >
              {d.name} を
              {answered ? "追加質問の対象に追加" : "追加して条件を確認"}
            </Button>
          ))}
          {full && (
            <small>追加機器と補足機器を合わせて 128 台まで選択できます。</small>
          )}
        </Alert>
      )}
    </section>
  );
}

export function InvestigationOptions({
  scoped,
  devices,
  ids,
  choose,
  focus,
  plan,
  extra,
  add,
  keys,
  update,
  commands,
  changeCommands,
  auto,
  allowMaterials,
  recommend,
  page,
  setPage,
}: {
  devices: Device[];
  ids: string[];
  choose: (v: string[]) => void;
  focus: string;
  plan: ReturnType<typeof planEvidence>;
  extra: string[];
  add: (ids: string[]) => void;
  keys: string[];
  update: (keys: string[]) => void;
  commands: string[];
  changeCommands: (v: string[]) => void;
  scoped: boolean;
  allowMaterials: boolean;
  auto: boolean;
  recommend: () => void;
  page: number;
  setPage: (n: number) => void;
}) {
  const candidates = devices.filter((d) =>
    scoped
      ? !focus || d.checks.includes(focus)
      : d.issues.includes(focus || "all"),
  );
  const toggle = (list: string[], v: string) =>
    list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
  const others = devices
    .filter((d) => !ids.includes(d.device))
    .sort(
      (a, b) => Number(plan.peers.has(b.name)) - Number(plan.peers.has(a.name)),
    );
  return (
    <>
      <strong>
        調査対象　{plan.origins.map((d) => d.name).join("、") || "未選択"}
      </strong>
      {!ids.length && (
        <p>
          質問に保存時の機器名を指定するか、対象機器を選んでください。特定できない場合は全台へ広げません。
        </p>
      )}
      <details open={!ids.length}>
        <summary>
          対象機器を選ぶ（
          {scoped
            ? "保存判定のある機器"
            : focus === "ospf"
              ? "OSPF 判定のある機器"
              : "FAIL／WARN のある機器"}{" "}
          {candidates.length} 台）
        </summary>
        {Array.from({ length: Math.ceil(candidates.length / 32) }, (_, i) => (
          <Button
            key={i}
            variant="link"
            onClick={() =>
              choose(candidates.slice(i * 32, i * 32 + 32).map((d) => d.device))
            }
          >
            {candidates.length <= 32
              ? "該当機器をすべて選択"
              : i * 32 +
                1 +
                "〜" +
                Math.min(candidates.length, i * 32 + 32) +
                " 台目を選択"}
          </Button>
        ))}
        <Button variant="link" onClick={() => choose([])}>
          質問から選び直す
        </Button>
        <div className="ai-evidence-list">
          {devices.map((d) => (
            <label key={d.device}>
              <input
                type="checkbox"
                checked={ids.includes(d.device)}
                disabled={ids.length >= 32 && !ids.includes(d.device)}
                onChange={() => choose(toggle(ids, d.device))}
              />{" "}
              {d.name}
              {!candidates.includes(d) ? "（該当なし）" : ""}
            </label>
          ))}
        </div>
      </details>
      {allowMaterials && ids.length > 0 && (
        <>
          <details>
            <summary>
              保存資料の一覧（選択中の {plan.picked.length} 台）
            </summary>
            <div className="ai-evidence-list">
              {plan.picked.map((d) => (
                <p key={d.id}>
                  <b>{d.name}</b>　{d.commands.join("、") || "対応する参照なし"}
                </p>
              ))}
            </div>
            <small>
              保存時の参照です。取得可否と秘密値除去後の内容は送信前に確認します。
            </small>
          </details>
          <details open={extra.length > 0}>
            <summary>対向機器などの資料を追加（{extra.length} 台）</summary>
            <div className="ai-evidence-list">
              {others.map((d) => (
                <label key={d.id}>
                  <input
                    type="checkbox"
                    checked={extra.includes(d.id)}
                    disabled={extra.length >= 128 && !extra.includes(d.id)}
                    onChange={() => add(toggle(extra, d.id))}
                  />{" "}
                  {d.name}
                  {plan.peers.has(d.name) ? "（LLDP 観測先）" : ""}
                </label>
              ))}
            </div>
          </details>
          <Flex>
            <strong>調査資料を追加（任意）</strong>
            {auto ? (
              <small>質問に合わせて選択中</small>
            ) : (
              <Button variant="link" isInline onClick={recommend}>
                推奨資料を選択
              </Button>
            )}
            <Button variant="link" isInline onClick={() => update([])}>
              判定だけにする
            </Button>
          </Flex>
          {savedTypes.map(([k, label]) => (
            <label key={k}>
              <input
                type="checkbox"
                checked={keys.includes(k)}
                onChange={(e) =>
                  update(toggleMaterial(keys, k, e.target.checked))
                }
              />{" "}
              {k === "related_config"
                ? "秘密値除去版の関連設定（対象ポート・検査に関係する設定）"
                : label}
            </label>
          ))}
          {!plan.all.length && (
            <p>
              対象機器に対応する保存資料の参照がありません。保存結果を選び直すか、判定だけで調査してください。
            </p>
          )}
          {keys.some(expanded) && focus === "errors" && (
            <label>
              <input
                type="checkbox"
                checked={keys.includes("counters")}
                onChange={() => update(toggle(keys, "counters"))}
              />{" "}
              ポート別エラーカウンター
            </label>
          )}
          {keys.includes("sanitized_show") && (
            <details>
              <summary>対象の show（{commands.length} 件）</summary>
              {plan.show.map((cmd) => (
                <label key={cmd}>
                  <input
                    type="checkbox"
                    checked={commands.includes(cmd)}
                    onChange={() => changeCommands(toggle(commands, cmd))}
                  />{" "}
                  {cmd}
                </label>
              ))}
            </details>
          )}
          {keys.some(expanded) && (
            <>
              <small>
                機器名、IP、構成情報や自由記述が残る場合があります。送信前に内容を確認してください。
              </small>
              {page > 1 && (
                <Button variant="link" onClick={() => setPage(1)}>
                  部分 {page} を選択中 ・ 先頭に戻る
                </Button>
              )}
            </>
          )}
        </>
      )}
    </>
  );
}

type Sources = {
  references: Record<string, string>;
  clipped?: number[];
  searched?: number[];
};

export type InvestigationAnswer = {
  hypothesis: string;
  suggestion: string;
  unknown: string;
  investigation?: Sources;
  sent_facts?: unknown[];
};

// R identifiers in model prose are ambiguous. Never upgrade them to
// citations, or use numbers in the answer to fetch additional evidence.
export function AnswerReferences({
  answer,
  rowCount = answer?.sent_facts?.length,
}: {
  answer?: InvestigationAnswer;
  rowCount?: number;
}) {
  const report = answer?.investigation;
  if (!answer || !report?.references) return null;
  const labels = new Map<string, string>();
  let ambiguous = false;
  for (const text of [answer.hypothesis, answer.suggestion, answer.unknown]) {
    for (const match of text.matchAll(
      /(?<![\w-])R([0-9]+)(?![\w-])|資料\s*([0-9]+(?:\s*[,、，]\s*[0-9]+)*)/gu,
    )) {
      const row = match[1];
      if (row) ambiguous = true;
      for (const id of row ? [row] : match[2].split(/\s*[,、，]\s*/u)) {
        const key = row ? "R" + id : "資料 " + id;
        if (labels.has(key)) continue;
        const title = report.references[id];
        const flags = [
          report.clipped?.includes(Number(id)) && "末尾省略",
          report.searched?.includes(Number(id)) && "検索結果",
        ]
          .filter(Boolean)
          .join("・");
        const source = title
          ? title + (flags ? "（" + flags + "）" : "")
          : "参照した資料に該当なし";
        if (!row) labels.set(key, source);
        else if (
          rowCount !== undefined &&
          Number(id) >= 1 &&
          Number(id) <= rowCount
        )
          labels.set(
            key,
            "判定表の " + id + " 行目。資料番号との対応は未確認です。",
          );
        else
          labels.set(
            key,
            (rowCount === undefined
              ? "判定行は未確認。"
              : "該当する判定行なし。") +
              (title ? "対応候補は資料 " + id + "　" + source : source),
          );
      }
    }
  }
  if (!labels.size) return null;
  return (
    <section className="ai-materials" aria-label="回答中の番号">
      <strong>回答中の番号</strong>
      {ambiguous && (
        <p>
          R は判定表の行番号です。AI
          が本文で資料番号と混同した可能性があります。
        </p>
      )}
      <ul>
        {Array.from(labels, ([key, value]) => (
          <li key={key}>
            <strong>{key}</strong>　{value}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function InvestigationReport({
  value,
}: {
  value?: Sources & {
    rounds: string[][];
    supplement_round?: number;
    repeated_read?: boolean;
    local_facts?: { evidence: number[]; lines: string[] }[];
    reads?: Record<
      string,
      { lines: number; search: boolean; clipped: boolean }
    >[];
    unread?: number;
    unavailable?: number;
    missing_reasons?: Record<string, string>;
    facts: { evidence: number[]; lines: string[] }[];
    repair?: {
      evidence: number[];
      reason: string;
      forward: string;
      rollback: string;
    };
  };
}) {
  if (!value) return null;
  const { rounds, references, facts, repair } = value;
  return (
    <section className="ai-materials">
      <strong>調査の経過</strong>
      {value.repeated_read && (
        <p>同じ条件の再要求を読み飛ばし、参照済みの資料で回答しました。</p>
      )}
      {value.reads && (
        <p>
          参照 {Object.keys(references).length} 件 ・ 未読 {value.unread} 件 ・
          取得不可 {value.unavailable}{" "}
          件。追加する場合は条件を編集して再確認してください。
        </p>
      )}
      {Boolean(value.clipped?.length) && (
        <p>最終回答で末尾を省略した資料番号　{value.clipped?.join("、")}</p>
      )}
      {Boolean(value.searched?.length) && (
        <p>最終回答で検索結果を使った資料番号　{value.searched?.join("、")}</p>
      )}
      {value.local_facts?.map((fact, i) => (
        <div key={i}>
          <strong>
            省略前の資料を alred 内で照合（資料 {fact.evidence.join("、")}）
          </strong>
          {fact.lines.map((text, j) => (
            <p key={j}>{text}</p>
          ))}
        </div>
      ))}
      {value.supplement_round && (
        <p>
          {value.supplement_round}{" "}
          回目の選択で、資料の不足を補うため確認済みの範囲から追加で読み取りました。
        </p>
      )}
      {value.missing_reasons &&
        Object.keys(value.missing_reasons).length > 0 && (
          <details>
            <summary>取得できなかった資料 {value.unavailable} 件</summary>
            <ul>
              {Object.entries(value.missing_reasons).map(([title, reason]) => (
                <li key={title}>
                  {title} ・ {reason}
                </li>
              ))}
            </ul>
          </details>
        )}
      <details>
        <summary>参照した資料 {Object.keys(references).length} 件</summary>
        {rounds.map((r, i) => (
          <div key={i}>
            {i + 1} 回目の選択
            <ul>
              {r.map((t) => {
                const id =
                  Object.keys(references).find((k) => references[k] === t) ??
                  "";
                const entry = value.reads?.[i]?.[id];
                return (
                  <li key={t}>
                    資料 {id}　{t}
                    {entry && (
                      <span>
                        （{entry.search ? "検索" : "読取"} {entry.lines} 行
                        {entry.clipped ? "・末尾省略" : ""}）
                      </span>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </details>
      {facts.map((f, i) => (
        <div key={i}>
          {f.evidence.length > 0 && (
            <strong>保存資料の照合（資料 {f.evidence.join("、")}）</strong>
          )}
          {f.lines.map((text, j) => (
            <p key={j}>{text}</p>
          ))}
        </div>
      ))}
      {repair ? (
        <Alert isInline variant="warning" title="レビュー用の復元案（未実行）">
          <p>
            {repair.reason}（資料 {repair.evidence.join("、")}）
            。現在の設定・設計値・アドレス重複・管理経路への影響を確認してください。
          </p>
          <strong>修正案</strong>
          <pre>{repair.forward}</pre>
          <strong>切り戻し案（調査時点の設定）</strong>
          <pre>{repair.rollback}</pre>
          <p>
            変更前後に両端の Hello / Dead、隣接
            FULL、経路と到達性を確認してください。切り戻すと異常が再発する可能性があります。
          </p>
        </Alert>
      ) : (
        <p>
          検証済みの修正案・切り戻し案はありません。AI
          の推定を設定変更に使わないでください。
        </p>
      )}
    </section>
  );
}
