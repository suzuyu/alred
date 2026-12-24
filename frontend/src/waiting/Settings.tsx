import React, { useState, useRef, useEffect } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { useWaiting } from "./Waiting";
import {
  animations,
  entries,
  games,
  modes,
  names,
  standard,
  targets,
  type Division,
  type Policy,
  type Choice,
  type Mode,
  type Options,
  type Result,
} from "./registry";
import { defaults, presets, ranked } from "./records";

type Context = NonNullable<ReturnType<typeof useWaiting>>;
type Row = Pick<Result, "score" | "won" | "seconds" | "skin" | "course"> & {
  mine: boolean;
  player: string;
  entry: string;
  recorded_at: number;
};
type Board = { revision: number; entries: Row[]; mine: Row | null };
const boardPath = "waiting/packet-runner";
const toggle = <T,>(list: T[], id: T) =>
  list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
const titles = {
  duration: "プレイ時間",
  difficulty: "難易度",
  ramp: "加速",
  variant: "コース",
  practice: "練習開始地点",
  guide: "回避ガイド",
};

function Authorize({
  ctx,
  path,
  body,
  label,
  done,
}: {
  ctx: Context;
  path: string;
  body: {
    revision: number;
    policy?: Policy;
    entry?: string;
    duration?: Division;
  };
  label: string;
  done: () => void;
}) {
  const [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [ok, confirm] = useState(false);
  const [error, fail] = useState(""),
    [busy, pending] = useState(false);
  async function save() {
    pending(true);
    fail("");
    try {
      const result = await ctx.request(
        path,
        { ...body, reason, current_password: password },
        body.revision,
      );
      if (result.result.saved === false)
        throw Error("共有記録の更新を確認できません。再取得してください。");
      done();
      await ctx.refresh();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      setPassword("");
      pending(false);
      confirm(false);
    }
  }
  return (
    <fieldset className="waiting-fields" disabled={busy}>
      <legend>{label}</legend>
      <label>
        操作理由
        <input
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      <label>
        管理者の現在のパスワード
        <input
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      <label>
        <input
          type="checkbox"
          checked={ok}
          onChange={(e) => confirm(e.target.checked)}
        />{" "}
        全利用者への影響を確認しました
      </label>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        isDisabled={busy || !reason.trim() || !password || !ok}
        onClick={() => void save()}
      >
        再認証して{label}
      </Button>
    </fieldset>
  );
}

function Ranking({ ctx, admin = false }: { ctx: Context; admin?: boolean }) {
  const [duration, select] = useState<Division>(
    !admin && ctx.records.options.duration === 180 ? 180 : 60,
  );
  return (
    <section className="waiting-fields">
      <h3>サーバーランキング</h3>
      <label>
        ランキング部門
        <select
          value={duration}
          onChange={(e) => select(e.target.value === "60" ? 60 : 180)}
        >
          <option value={60}>1 分・ライフ 1</option>
          <option value={180}>3 分・ライフ 4</option>
        </select>
      </label>
      <p>
        全 Project 共通・各部門上位 {ctx.policy.limit} 件。部門ごとに 1 人 1
        記録です。 標準難易度・標準加速・おまかせの通しプレイが対象です。
      </p>
      <RankingBoard
        key={duration}
        ctx={ctx}
        admin={admin}
        duration={duration}
      />
    </section>
  );
}

function RankingBoard({
  ctx,
  admin,
  duration,
}: {
  ctx: Context;
  admin: boolean;
  duration: Division;
}) {
  const [board, setBoard] = useState<Board>();
  const [pending, setPending] = useState(false);
  const [failure, fail] = useState(""),
    [notice, tell] = useState("");
  const [remove, setRemove] = useState<Row | "all">();
  const [name, setName] = useState(ctx.records.info.player);
  const recent = ctx.records.recent(duration);
  const query = "?duration=" + duration;
  const division = duration === 60 ? "1 分・ライフ 1" : "3 分・ライフ 4";
  async function load(action: "read" | "post" | "delete" = "read") {
    setPending(true);
    fail("");
    tell("");
    setRemove(undefined);
    try {
      const score = action === "post" && recent;
      const payload = score
        ? {
            ...standard,
            duration,
            rules: games["packet-runner"].versions[duration],
            player: name.trim(),
            score: score.score,
            won: score.won,
            seconds: score.seconds,
            course: score.course,
            skin: score.skin,
            points: score.points,
          }
        : undefined;
      const updated: Board =
        action === "delete"
          ? await ctx.request(
              boardPath + "/" + board?.mine?.entry + "/remove" + query,
              {},
            )
          : await ctx.request(payload ? boardPath : boardPath + query, payload);
      setBoard(updated);
      if (score) {
        ctx.records.info.player = name.trim();
        ctx.records.save();
        tell(
          !updated.mine
            ? "上位 10 件に届かなかったため、共有記録は保存されませんでした。"
            : updated.mine.score === score.score
              ? "あなたの最高記録を確認しました。"
              : "前回の最高記録を維持しました。",
        );
      } else if (action === "delete") tell("自分の記録を削除しました。");
    } catch (e) {
      fail((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  return (
    <div className="waiting-fields">
      {!admin && !recent && (
        <p>{division} の登録対象の個人記録はありません。</p>
      )}
      {!admin && recent && (
        <>
          <label>
            公開ニックネーム（1～12 文字）
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <p>
            {division} の直近の対象記録 {recent.score}{" "}
            点。登録すると名前と成績がサーバー内で共有されます。
          </p>
          <Button
            isDisabled={
              pending || !name.trim() || Array.from(name.trim()).length > 12
            }
            onClick={() => void load("post")}
          >
            共有ランキングに登録
          </Button>
        </>
      )}
      {failure && <Alert isInline variant="warning" title={failure} />}
      {notice && <p role="status">{notice}</p>}
      {board && (
        <>
          <div className="account-table-scroll">
            <table className="account-table" aria-label="サーバーランキング">
              <thead>
                <tr>
                  <th>順位</th>
                  <th>名前</th>
                  <th>得点</th>
                  <th>時間</th>
                  <th>結果</th>
                  {admin && <th>操作</th>}
                </tr>
              </thead>
              <tbody>
                {board.entries.map((r, i) => (
                  <tr key={r.entry}>
                    <td>{i + 1}</td>
                    <td>
                      {r.player}
                      {r.mine ? "（自分）" : ""}
                    </td>
                    <td>{r.score}</td>
                    <td>{r.seconds} 秒</td>
                    <td>{r.won ? "クリア" : "終了"}</td>
                    {admin && (
                      <td>
                        <Button variant="link" onClick={() => setRemove(r)}>
                          削除
                        </Button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!board.entries.length && <p>共有記録はありません。</p>}
          <div className="waiting-actions">
            <Button
              variant="secondary"
              isDisabled={pending}
              onClick={() => void load()}
            >
              順位を更新
            </Button>
            {admin && board.entries.length > 0 && (
              <>
                <a
                  href={
                    "data:application/json;charset=utf-8," +
                    encodeURIComponent(
                      JSON.stringify(
                        board.entries.map(({ entry, mine, ...row }) => row),
                        null,
                        2,
                      ),
                    )
                  }
                  download={
                    duration === 60
                      ? "packet-runner-60-1.json"
                      : "packet-runner.json"
                  }
                >
                  表示中の順位を JSON で保存
                </a>
                <Button variant="danger" onClick={() => setRemove("all")}>
                  この部門を初期化
                </Button>
              </>
            )}
            {!admin && board.mine && (
              <Button variant="link" onClick={() => setRemove(board.mine!)}>
                自分の共有記録を削除
              </Button>
            )}
          </div>
          {remove && (
            <>
              <strong>
                {division} の
                {remove === "all"
                  ? "非表示の順位を含む全記録"
                  : remove.player + " の記録"}
                を削除しますか？
              </strong>
              {admin ? (
                <Authorize
                  key={remove === "all" ? remove : remove.entry}
                  ctx={ctx}
                  path="admin/waiting/remove"
                  body={{
                    duration,
                    revision: board.revision,
                    entry: remove === "all" ? remove : remove.entry,
                  }}
                  label="削除を確定"
                  done={() => void load()}
                />
              ) : (
                <Button
                  variant="danger"
                  isDisabled={pending}
                  onClick={() => void load("delete")}
                >
                  削除を確定
                </Button>
              )}
              <Button variant="link" onClick={() => setRemove(undefined)}>
                戻る
              </Button>
            </>
          )}
        </>
      )}
    </div>
  );
}

export function WaitingAdmin() {
  const ctx = useWaiting();
  const [message, tell] = useState("");
  return (
    <details className="waiting-fields">
      <summary>待機アニメーション・ミニゲーム</summary>
      {message && <p role="status">{message}</p>}
      {ctx ? (
        <AdminForm
          key={ctx.key + ctx.policy.revision}
          ctx={ctx}
          done={() => tell("待機画面の設定を保存しました。")}
        />
      ) : (
        <p>待機画面の設定を取得しています。</p>
      )}
    </details>
  );
}
function AdminForm({ ctx, done }: { ctx: Context; done: () => void }) {
  const [p, set] = useState(ctx.policy);
  const [review, confirm] = useState(false);
  const [board, show] = useState(false);
  function change(fields: Partial<Policy>) {
    const updated = { ...p, ...fields };
    if (!updated.animations.length) updated.games = [];
    if (!updated.games.length) updated.shared = false;
    if (!modes(updated).some(([id]) => id === updated.initial))
      updated.initial = "off";
    set(updated);
    confirm(false);
  }
  const valid =
    !p.animations.length ||
    (p.skins.some((s) => !p.games.length || s !== 2) &&
      p.animate_on.length > 0 &&
      (!p.games.length || p.play_on.some((t) => p.animate_on.includes(t))));
  return (
    <>
      <p>
        全 Project
        に適用します。許可を外した項目は個人設定から消えます。記録は保持します。
      </p>
      <fieldset disabled={review} className="waiting-fields">
        <legend>利用を許可する種類</legend>
        {entries(animations).map(([id, item]) => (
          <label key={id}>
            <input
              type="checkbox"
              checked={p.animations.includes(id)}
              onChange={() => change({ animations: toggle(p.animations, id) })}
            />{" "}
            {item.label}を許可
          </label>
        ))}
        {!!p.animations.length && (
          <>
            <div className="waiting-actions">
              {names.map((name, id) => (
                <label key={name}>
                  <input
                    type="checkbox"
                    checked={p.skins.includes(id)}
                    onChange={() => change({ skins: toggle(p.skins, id) })}
                  />{" "}
                  {name}
                </label>
              ))}
            </div>
            {entries(games).map(([id, item]) => (
              <label key={id}>
                <input
                  type="checkbox"
                  checked={p.games.includes(id)}
                  onChange={() => change({ games: toggle(p.games, id) })}
                />{" "}
                {item.label} を許可
              </label>
            ))}
            <table className="account-table">
              <thead>
                <tr>
                  <th>対象</th>
                  <th>アニメーション</th>
                  {!!p.games.length && <th>ゲーム</th>}
                </tr>
              </thead>
              <tbody>
                {entries(targets).map(([t, label]) => (
                  <tr key={t}>
                    <td>{label}</td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={label + " のアニメーション"}
                        checked={p.animate_on.includes(t)}
                        onChange={() =>
                          change({ animate_on: toggle(p.animate_on, t) })
                        }
                      />
                    </td>
                    {!!p.games.length && (
                      <td>
                        <input
                          type="checkbox"
                          aria-label={label + " のゲーム"}
                          disabled={!p.animate_on.includes(t)}
                          checked={
                            p.animate_on.includes(t) && p.play_on.includes(t)
                          }
                          onChange={() =>
                            change({ play_on: toggle(p.play_on, t) })
                          }
                        />
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
            <label>
              個人設定がない場合の初期表示
              <select
                value={p.initial}
                onChange={(e) => change({ initial: e.target.value as Mode })}
              >
                {modes(p).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            {!!p.games.length && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={p.shared}
                    onChange={() => change({ shared: !p.shared })}
                  />{" "}
                  サーバー共有ランキングを許可
                </label>
                {p.shared && (
                  <label>
                    順位の表示件数
                    <select
                      value={p.limit}
                      onChange={(e) => change({ limit: +e.target.value })}
                    >
                      <option>5</option>
                      <option>10</option>
                    </select>
                  </label>
                )}
              </>
            )}
          </>
        )}
      </fieldset>
      {!valid && (
        <p>
          初期利用できるキャラクターと、許可する種類ごとの対象を選んでください。三毛猫は
          2,500 点で解放されます。
        </p>
      )}
      {!review ? (
        <Button
          variant="secondary"
          isDisabled={!valid}
          onClick={() => confirm(true)}
        >
          待機画面の変更内容を確認
        </Button>
      ) : (
        <>
          <Authorize
            ctx={ctx}
            path="admin/waiting"
            body={{ revision: p.revision, policy: p }}
            label="待機設定を保存"
            done={done}
          />
          <Button variant="link" onClick={() => confirm(false)}>
            編集に戻る
          </Button>
        </>
      )}
      {ctx.policy.shared && (
        <>
          <Button variant="link" onClick={() => show(!board)}>
            ランキングを管理
          </Button>
          {board && <Ranking ctx={ctx} admin />}
        </>
      )}
    </>
  );
}

export function WaitingSettingsButton({ close }: { close: () => void }) {
  const ctx = useWaiting();
  if (!ctx?.policy.animations.length) return null;
  return (
    <Button
      variant="secondary"
      onClick={() => {
        close();
        ctx.setSettings(true);
      }}
    >
      待機画面の設定
    </Button>
  );
}
export function WaitingSettings() {
  const ctx = useWaiting();
  if (!ctx?.settings || !ctx.policy.animations.length) return null;
  return <Personal key={ctx.key + ":" + ctx.policy.revision} ctx={ctx} />;
}
function Personal({ ctx }: { ctx: Context }) {
  const { records, policy } = ctx;
  const [choice, set] = useState<Choice>(ctx.choice);
  const [persist, keep] = useState(records.persistent);
  const [options, edit] = useState<Options>(records.options);
  const [error, fail] = useState(""),
    [busy, pending] = useState(false);
  const [clearing, clear] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);
  const table = records.board(options).read();
  const game = policy.games.length > 0;
  async function save() {
    pending(true);
    fail("");
    try {
      await ctx.request("waiting", choice, choice.revision);
      if (game) records.configure(options, persist);
      await ctx.refresh();
      if (!game || !records.failed) ctx.setSettings(false);
      else
        fail(
          "端末への保存を確認できません。ブラウザーの保存設定を確認してください。",
        );
    } catch (e) {
      fail((e as Error).message);
    } finally {
      pending(false);
    }
  }
  return (
    <dialog
      className="waiting-dialog"
      ref={dialog}
      aria-label="待機画面の設定"
      onCancel={() => ctx.setSettings(false)}
    >
      <div className="waiting-fields">
        <Title headingLevel="h2">待機画面の設定</Title>
        <label>
          待機中の表示
          <select
            value={choice.mode}
            onChange={(e) => set({ ...choice, mode: e.target.value as Mode })}
          >
            {modes(policy).map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {choice.mode !== "off" && (
          <fieldset className="waiting-actions">
            <legend>表示対象</legend>
            {entries(targets).map(
              ([id, label]) =>
                policy.animate_on.includes(id) && (
                  <label key={id}>
                    <input
                      type="checkbox"
                      checked={choice.targets.includes(id)}
                      onChange={() =>
                        set({ ...choice, targets: toggle(choice.targets, id) })
                      }
                    />{" "}
                    {label}
                    {choice.mode === "packet-runner" &&
                      !policy.play_on.includes(id) &&
                      "（キャラクター）"}
                  </label>
                ),
            )}
          </fieldset>
        )}
        {choice.mode !== "off" && (
          <label>
            キャラクター
            <select
              value={choice.skin}
              onChange={(e) => set({ ...choice, skin: +e.target.value })}
            >
              {names.map(
                (name, i) =>
                  policy.skins.includes(i) &&
                  (i !== 2 || records.info.high >= 2500 || !game) && (
                    <option key={i} value={i}>
                      {name}
                    </option>
                  ),
              )}
            </select>
          </label>
        )}
        {game && (
          <>
            <details open={choice.mode === "packet-runner"}>
              <summary>Packet Runner の設定</summary>
              <p>
                キャラクターを押して開き、次の操作でスタートします。処理が終了するとゲームも閉じます。
                {policy.skins.includes(2) &&
                  "三毛猫は通しプレイで 2,500 点から選べます。"}
              </p>
              <div className="waiting-grid">
                {entries(presets).map(([k, list]) => (
                  <label key={k}>
                    {titles[k]}
                    <select
                      value={options[k]}
                      onChange={(e) =>
                        edit({
                          ...options,
                          [k]: k === "guide" ? e.target.value : +e.target.value,
                        })
                      }
                    >
                      {list.map(([id, label]) => (
                        <option key={id} value={id}>
                          {label}
                        </option>
                      ))}
                    </select>
                  </label>
                ))}
              </div>
              <p>
                {options.duration === 60 &&
                  "1 分版はシールドがない状態で 1 回当たると終了します。"}
                時間・難易度・加速・コース・開始地点・キャラクターを変えるとプレイは最初に戻ります。
              </p>
              <Button variant="link" onClick={() => edit(defaults)}>
                標準設定に戻す
              </Button>
            </details>
            <label>
              <input
                type="checkbox"
                checked={persist}
                onChange={() => keep(!persist)}
              />{" "}
              ゲーム設定・個人記録をこの端末に保存
            </label>
            <small>
              共有端末ではオフを推奨します。オフで保存すると端末の保存分を削除します。
            </small>
            {records.failed && (
              <Alert
                isInline
                variant="warning"
                title="端末の保存領域を確認できません。記録はこの画面を開いている間だけ利用できます。"
              />
            )}
            <details>
              <summary>
                個人記録・実績（全条件の最高 {records.info.high} 点）
              </summary>
              <p>{records.info.medals.join(" ・ ") || "実績はありません。"}</p>
              {ranked(options) && (
                <p>
                  {
                    presets.duration.find(
                      ([id]) => id === options.duration,
                    )?.[1]
                  }
                  ・
                  {
                    presets.difficulty.find(
                      ([id]) => id === options.difficulty,
                    )?.[1]
                  }
                  ・加速{presets.ramp.find(([id]) => id === options.ramp)?.[1]}{" "}
                  の順位
                </p>
              )}
              {ranked(options) ? (
                <ol>
                  {table.map((r, i) => (
                    <li key={i}>
                      {r.player}　{r.score} 点　{r.seconds} 秒
                    </li>
                  ))}
                </ol>
              ) : (
                <p>練習は記録しません。</p>
              )}
              {clearing ? (
                <>
                  <Button
                    variant="danger"
                    onClick={() => {
                      records.clear();
                      clear(false);
                      if (choice.skin === 2)
                        set({
                          ...choice,
                          skin: policy.skins.find((n) => n !== 2)!,
                        });
                    }}
                  >
                    個人記録の削除を確定
                  </Button>
                  <Button variant="link" onClick={() => clear(false)}>
                    取消
                  </Button>
                </>
              ) : (
                <Button variant="link" onClick={() => clear(true)}>
                  個人記録を削除
                </Button>
              )}
            </details>
            {policy.shared && <Ranking ctx={ctx} />}
          </>
        )}
        {error && <Alert isInline variant="warning" title={error} />}
        <div className="waiting-actions">
          <Button isDisabled={busy} onClick={() => void save()}>
            待機設定を保存
          </Button>
          <Button variant="link" onClick={() => ctx.setSettings(false)}>
            閉じる
          </Button>
        </div>
      </div>
    </dialog>
  );
}
