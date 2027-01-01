import React, { useState, useRef, useEffect } from "react";
import { apiContract, readAPIResponse } from "./api-response";
import {
  Access,
  Space,
  Settings,
  hierarchy,
  listLengths,
  layers,
  Layer,
} from "./ipamModel";

export function Dialog({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current!,
      anchor = document.activeElement as HTMLElement;
    d.showModal();
    return () => {
      d.close();
      anchor?.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog
      className="ipam-dialog"
      aria-label={title}
      ref={ref}
      onCancel={(event) => {
        event.stopPropagation();
        close();
      }}
    >
      <header>
        <h3>{title}</h3>
        <button onClick={close}>閉じる</button>
      </header>
      {children}
    </dialog>
  );
}

export function HierarchyForm({
  a,
  space,
  personal,
  save,
  close,
}: {
  a: Access;
  space?: Space;
  personal: Settings;
  save: (next: Settings) => void;
  close: () => void;
}) {
  const [af, setAF] = useState(4),
    [key, setKey] = useState(space?.key || a.view.spaces[0]?.key || ""),
    [target, setTarget] = useState(""),
    [lengths, setLengths] = useState(""),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const s = a.view.spaces.find((s) => s.key === key);
  const [layer, setLayer] = useState<Layer>(s?.layer || "overlay");
  const vrf = "vrf:" + key;
  const f = layer + af;
  const active = s && hierarchy(s, af, personal);
  const options = Object.entries(a.view.targets).filter(
    ([k, v]) => v.manage && (!v.layer || k === vrf),
  );
  useEffect(() => {
    const initial = target ? a.view.settings[target]?.[f] : personal[vrf]?.[f];
    setLengths(initial ? listLengths(initial) : "");
    setError("");
  }, [af, key, target, layer]);
  const submit = async (reset: boolean) => {
    const ns = reset
      ? []
      : lengths
          .trim()
          .split(/[\s,→、]+/)
          .map((x) => (/^\/?\d+$/.test(x) ? Number(x.replace("/", "")) : NaN));
    if (
      ns.length > 8 ||
      ns.some(
        (n, i) =>
          !Number.isInteger(n) ||
          n < 0 ||
          n >= (af === 4 ? 32 : 128) ||
          (i > 0 && n <= ns[i - 1]),
      )
    ) {
      setError("IPv" + af + " の集約長を昇順で 8 個以内にしてください。");
      return;
    }
    setBusy(true);
    try {
      if (!target) {
        const value = { ...personal[vrf] };
        if (reset) delete value[f];
        else value[f] = ns;
        save({ ...personal, [vrf]: value });
      } else {
        await a.request(a.base + "/settings", {
          scope_id: a.scope,
          target,
          af,
          lengths: ns,
          layer,
          expected_revision: a.view.settings_revision,
          current_password: password,
          reason,
        });
        a.reload();
      }
      close();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  };
  return (
    <Dialog title="IPAM 設定" close={close}>
      <p>
        表示用の集約長を設定します。割当、実セグメント、収集条件は維持されます。
      </p>
      <fieldset disabled={busy}>
        {s && (
          <label>
            VRF・アドレス空間
            <select
              value={key}
              onChange={(e) => {
                const v = e.target.value;
                setKey(v);
                setLayer(a.view.spaces.find((t) => t.key === v)!.layer);
                setTarget("");
              }}
            >
              {a.view.spaces.map((v) => (
                <option key={v.key} value={v.key}>
                  {v.name} ／ {v.members.map((m) => m.name).join("・")}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          設定先
          <select
            value={target}
            onChange={(e) => {
              setTarget(e.target.value);
              if (s) setLayer(s.layer);
            }}
          >
            {s && <option value="">個人設定（このブラウザー）</option>}
            {!s && <option value="">選択してください</option>}
            {options.map(([k, v]) => (
              <option key={k} value={k}>
                {k === a.project
                  ? "Project"
                  : k === vrf
                    ? "VRF"
                    : a.view.spaces.some((v) =>
                          v.members.some((m) => m.scope === k),
                        )
                      ? "Fabric"
                      : "基盤"}{" "}
                ／ {v.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          種別
          <select
            disabled={!target || target === vrf}
            value={layer}
            onChange={(e) => setLayer(e.target.value as Layer)}
          >
            {Object.entries(layers).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label>
          アドレスファミリー
          <select value={af} onChange={(e) => setAF(Number(e.target.value))}>
            <option value="4">IPv4</option>
            <option value="6">IPv6</option>
          </select>
        </label>
        {active && s?.layer === layer && (
          <p>
            選択中の空間の適用値　{listLengths(active.lengths)}（{active.source}
            ）
          </p>
        )}
        <label>
          集約長
          <input
            placeholder={af === 4 ? "/16 /18 /24" : "/48 /64"}
            value={lengths}
            onChange={(e) => setLengths(e.target.value)}
          />
        </label>
        {target && (
          <>
            <label>
              変更理由
              <input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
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
          </>
        )}
        <div className="ip-row">
          <button
            className="primary"
            disabled={!s && !target}
            onClick={() => submit(false)}
          >
            集約長を保存
          </button>
          <button disabled={!s && !target} onClick={() => submit(true)}>
            解除して継承
          </button>
        </div>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </Dialog>
  );
}

type Options = {
  format: string;
  mask: boolean;
  full: boolean;
  space: string;
  split?: boolean;
  cidr?: string;
  query?: string;
};
export function useExport(a: Access) {
  const [state, set] = useState({ busy: false, message: "", error: "" });
  const task = useRef<{ stop: AbortController; path: string } | null>(null);
  function cancel() {
    const current = task.current;
    if (!current) return;
    task.current = null;
    current.stop.abort();
    if (current.path) a.request(current.path + "/cancel", {}).catch(() => {});
    set({ busy: false, message: "出力を中止しました。", error: "" });
  }
  useEffect(() => () => cancel(), []);
  async function download(options: Options) {
    if (task.current) return;
    const item = { stop: new AbortController(), path: "" };
    task.current = item;
    set({ busy: true, message: "対象と権限を照合中…", error: "" });
    let timer = 0;
    try {
      const path = a.base + "/exports";
      const result = await a.request(path, {
        scope_id: a.scope,
        generation: a.view.generation,
        ...options,
      });
      item.path = path + "/" + result.id;
      if (task.current !== item) {
        await a.request(item.path + "/cancel", {});
        return;
      }
      set({ busy: true, message: result.rows + " IP を出力中…", error: "" });
      let checking = false;
      timer = window.setInterval(async () => {
        if (checking) return;
        checking = true;
        try {
          const p = await a.request(item.path + "/progress");
          if (task.current === item)
            set({
              busy: true,
              message: p.done + " / " + p.rows + " IP を出力中…",
              error: "",
            });
        } catch {
          window.clearInterval(timer);
        } finally {
          checking = false;
        }
      }, 1500);
      const response = await fetch("/api/v1/" + item.path, {
        signal: item.stop.signal,
        credentials: "same-origin",
        headers: { "X-Alred-UI-Contract": apiContract },
      });
      if (!response.ok) await readAPIResponse(response);
      const blob = await response.blob();
      if (task.current !== item) return;
      const el = document.createElement("a");
      const url = URL.createObjectURL(blob);
      el.href = url;
      el.download = "ipam." + (options.split ? "zip" : options.format);
      el.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
      set({
        busy: false,
        message: result.rows + " IP の取得を開始しました。",
        error: "",
      });
    } catch (e) {
      if (task.current === item)
        set({
          busy: false,
          error: (e as Error).message + " 再作成してください。",
          message: "",
        });
    } finally {
      window.clearInterval(timer);
      if (task.current === item) task.current = null;
    }
  }
  return { ...state, cancel, download };
}

export function ExportForm({
  a,
  s,
  close,
  job,
}: {
  a: Access;
  s?: Space;
  close: () => void;
  job: ReturnType<typeof useExport>;
}) {
  const [space, setSpace] = useState(s?.key || ""),
    [format, setFormat] = useState("csv"),
    [mask, setMask] = useState(true),
    [full, setFull] = useState(false),
    [split, setSplit] = useState(false);
  return (
    <Dialog title="資料を出力" close={close}>
      <p>
        表示世代 {a.view.generation.slice(0, 12)} ／
        検索条件を外し、対象の全ページを取得します。
      </p>
      <fieldset disabled={job.busy}>
        <label>
          出力範囲
          <select
            aria-label="出力範囲"
            value={space}
            onChange={(e) => {
              setSpace(e.target.value);
              setSplit(false);
            }}
          >
            <option value="">閲覧可能な全体（選択範囲内）</option>
            {a.view.spaces.map((t) => (
              <option key={t.key} value={t.key}>
                {t.name} ／ {t.members.map((m) => m.name).join("・")}
              </option>
            ))}
          </select>
        </label>
        <label>
          形式
          <select
            aria-label="形式"
            value={format}
            onChange={(e) => setFormat(e.target.value)}
          >
            <option value="csv">CSV（UTF-8）</option>
            <option value="xlsx">Excel（8 シート）</option>
            <option value="html">単体 HTML（オフライン検索）</option>
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            checked={mask}
            disabled={!a.view.can_unmask}
            onChange={(e) => setMask(e.target.checked)}
          />{" "}
          機器名、IF、MAC をマスク（IP は残ります）
        </label>
        <label>
          <input
            type="checkbox"
            checked={full}
            onChange={(e) => setFull(e.target.checked)}
          />{" "}
          未観測の IPv4 も含める
        </label>
        {!space && (
          <label>
            <input
              type="checkbox"
              checked={split}
              onChange={(e) => setSplit(e.target.checked)}
            />{" "}
            空間別に ZIP へまとめる
          </label>
        )}
        <p>
          実境界を含みます。IPv6 は記録のみ。上限は 100,000 IP、64 MiB です。
        </p>
        <button
          className="primary"
          onClick={() => job.download({ space, format, mask, full, split })}
        >
          ダウンロード
        </button>
      </fieldset>
      <Progress job={job} />
    </Dialog>
  );
}
export function Progress({ job }: { job: ReturnType<typeof useExport> }) {
  return (
    <>
      {job.busy && (
        <>
          <progress />
          <button onClick={job.cancel}>中止</button>
        </>
      )}
      <span role="status">{job.message}</span>
      {job.error && <p role="alert">{job.error}</p>}
    </>
  );
}
