import React, {
  useState,
  useRef,
  useEffect,
  useCallback,
  useContext,
  useLayoutEffect,
} from "react";
import { Button } from "@patternfly/react-core";
import { Records } from "./records";
import {
  animations,
  games,
  type Display,
  type Request,
  type Controls,
  type Target,
} from "./registry";
import "./waiting.css";

type ContextValue = Display & {
  dark: boolean;
  request: Request;
  refresh: () => Promise<void>;
  records: Records;
  settings: boolean;
  setSettings: (v: boolean) => void;
  active: string;
  claim: (key: string) => () => void;
};
const Context = React.createContext<ContextValue | null>(null);
export const useWaiting = () => useContext(Context);

export function WaitingProvider({
  identity,
  dark,
  request,
  children,
}: {
  identity: string | null;
  dark: boolean;
  request: Request;
  children: React.ReactNode;
}) {
  const [data, setData] = useState<{ owner: string; display: Display } | null>(
    null,
  );
  const [settings, setSettings] = useState(false);
  const [slots, setSlots] = useState<string[]>([]);
  const claim = useCallback((key: string) => {
    setSlots((list) => [...list, key]);
    return () => setSlots((list) => list.filter((k) => k !== key));
  }, []);
  const send = useRef(request);
  send.current = request;
  const generation = useRef(0);
  const owner = useRef(identity);
  owner.current = identity;
  const refresh = useCallback(async () => {
    if (owner.current !== identity) return;
    const n = ++generation.current;
    if (!identity) return;
    try {
      const display: Display = await send.current("waiting");
      if (n === generation.current) setData({ owner: identity, display });
    } catch {
      if (n === generation.current) setData(null);
    }
  }, [identity]);
  useEffect(() => {
    setSettings(false);
    setData(null);
    if (!identity) return;
    const check = () => {
      if (!document.hidden) void refresh();
    };
    check();
    const timer = setInterval(check, 15000);
    document.addEventListener("visibilitychange", check);
    return () => {
      generation.current++;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [refresh]);
  const display = data?.owner === identity ? data?.display : null;
  useEffect(() => {
    if (!display?.policy.animations.length) setSettings(false);
  }, [display?.policy.animations.length]);
  const cache = useRef<Records>();
  if (!identity) cache.current = undefined;
  if (display && cache.current?.key !== "alred.waiting." + display.key)
    cache.current = new Records(display.key);
  const records = cache.current;
  const locked =
    display?.choice.skin === 2 &&
    display.policy.games.length &&
    records &&
    records.info.high < 2500;
  const value =
    display && records
      ? {
          ...display,
          choice: locked
            ? {
                ...display.choice,
                skin: display.policy.skins.find((i) => i !== 2)!,
              }
            : display.choice,
          refresh,
          dark,
          request,
          records,
          settings,
          setSettings,
          claim,
          active: slots.find((s) => s.startsWith("ai:")) ?? slots[0],
        }
      : null;
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

class Isolation extends React.Component<
  { children: React.ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export function Waiting({
  id,
  target,
  paused = false,
}: {
  id: string;
  target: Target;
  paused?: boolean;
}) {
  const ctx = useWaiting();
  if (
    !ctx ||
    !id ||
    ctx.choice.mode === "off" ||
    !ctx.policy.animations.includes("character") ||
    !ctx.choice.targets.includes(target) ||
    !ctx.policy.animate_on.includes(target)
  )
    return null;
  const allowed =
    ctx.choice.mode === "packet-runner" &&
    ctx.policy.games.includes("packet-runner") &&
    ctx.policy.play_on.includes(target);
  return (
    <Isolation key={ctx.key + target + id}>
      <Slot ctx={ctx} target={target} allowed={allowed} paused={paused} />
    </Isolation>
  );
}
function Slot({
  ctx,
  target,
  allowed,
  paused,
}: {
  ctx: ContextValue;
  target: Target;
  allowed: boolean;
  paused: boolean;
}) {
  const slot = target + ":" + React.useId();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), 3000);
    return () => clearTimeout(timer);
  }, []);
  useEffect(
    () => (ready ? ctx.claim(slot) : undefined),
    [ready, slot, ctx.claim],
  );
  const container = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = container.current;
    return () => {
      if (node?.contains(document.activeElement)) {
        const parent = node.closest(".job-progress") || node.parentElement;
        const label = parent?.querySelector<HTMLElement>('[role="status"]');
        if (label) {
          label.tabIndex = -1;
          label.focus({ preventScroll: true });
        }
      }
    };
  }, [ready, ctx.active === slot]);
  if (!ready || ctx.active !== slot) return null;
  return (
    <div ref={container} className="waiting-slot">
      <Companion
        key={String(allowed)}
        ctx={ctx}
        allowed={allowed}
        paused={paused}
      />
    </div>
  );
}

function Companion({
  ctx,
  allowed,
  paused,
}: {
  ctx: ContextValue;
  allowed: boolean;
  paused: boolean;
}) {
  const { records, dark, choice } = ctx;
  const [play, setPlay] = useState(false);
  const [hold, setHold] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState(false);
  const canvas = useRef<HTMLCanvasElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const controller = useRef<Controls>();
  const trigger = useRef<HTMLButtonElement>(null);
  const { duration, difficulty, ramp, practice, variant, guide } =
    records.options;
  const skin = choice.skin;
  const current = useRef({
    dark,
    guide,
    player: records.info.player,
    paused: false,
  });
  current.current = {
    dark,
    guide,
    player: records.info.player,
    paused: paused || hold || ctx.settings,
  };
  const apply = () => {
    const c = controller.current;
    const a = current.current;
    if (!c) return;
    try {
      c.pause(a.paused);
      c.setDark(a.dark);
      c.setGuide?.(a.guide);
      c.setPlayer?.(a.player);
    } catch {
      setFailed(true);
    }
  };
  useEffect(() => {
    if (failed) return;
    let live = true;
    const onError = () => {
      if (live) setFailed(true);
    };
    async function load() {
      const params = { skin, dark: current.current.dark, onError };
      if (play) {
        const { mountRunner } = await games["packet-runner"].load();
        if (!live || !host.current) return;
        const opts = records.options;
        setResult(false);
        controller.current = mountRunner(host.current, {
          ...params,
          ...current.current,
          settings: opts,
          scoreTable: records.board(opts),
          onStart: () => setResult(false),
          onResult: (r) => {
            if (live) {
              records.finish(opts, r);
              setResult(true);
            }
          },
        });
        if (!current.current.paused && document.activeElement === host.current)
          controller.current.focus?.();
      } else {
        const animation = await animations.character.load();
        if (!live || !canvas.current) return;
        controller.current = animation.mount(canvas.current, params);
      }
      apply();
    }
    void load().catch(onError);
    return () => {
      live = false;
      controller.current?.destroy();
      controller.current = undefined;
    };
  }, [
    play,
    records,
    skin,
    duration,
    difficulty,
    ramp,
    practice,
    variant,
    failed,
  ]);
  useEffect(apply, [dark, guide, records.info.player, current.current.paused]);
  const opened = useRef(false);
  useLayoutEffect(() => {
    if (play) {
      host.current?.focus({ preventScroll: true });
      opened.current = true;
    } else if (opened.current) trigger.current?.focus({ preventScroll: true });
  }, [play]);
  if (failed)
    return (
      <small>
        待機画面を読み込めませんでした。処理状況は上の表示で確認できます。
      </small>
    );
  const scene = (
    <canvas ref={canvas} className="waiting-city" aria-hidden="true" />
  );
  if (!play)
    return allowed ? (
      <button
        type="button"
        className="waiting-open"
        aria-label="Packet Runner を開く"
        disabled={paused}
        ref={trigger}
        onClick={() => setPlay(true)}
      >
        {scene}
      </button>
    ) : (
      scene
    );
  return (
    <>
      <div className="waiting-actions">
        <strong>Packet Runner</strong>
        <Button
          size="sm"
          variant="secondary"
          isDisabled={paused}
          onClick={() => setHold(!hold)}
        >
          {hold ? "再開" : "一時停止"}
        </Button>
        <Button
          size="sm"
          variant="link"
          onClick={() => {
            setHold(false);
            setPlay(false);
          }}
        >
          キャラクターに戻る
        </Button>
        {result && (
          <Button
            size="sm"
            variant="link"
            onClick={() => ctx.setSettings(true)}
          >
            個人記録
          </Button>
        )}
      </div>
      <div ref={host} tabIndex={-1} className="waiting-game" />
    </>
  );
}
