import { WaitingSettingsButton } from "./waiting/Settings";
import React, { useEffect, useState } from "react";
import {
  Button,
  Alert,
  Popover,
  ToggleGroup,
  ToggleGroupItem,
} from "@patternfly/react-core";

type Scheme = "system" | "light" | "dark";
type Contrast = "system" | "default" | "high" | "glass";

function useMedia(query: string) {
  const [matches, setMatches] = useState(
    () => window.matchMedia(query).matches,
  );
  useEffect(() => {
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [query]);
  return matches;
}

export function useAppearance(
  identity: string | null,
  request: (body?: object, revision?: number) => Promise<any>,
) {
  const [revision, setRevision] = useState(1);
  const [ready, setReady] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const generation = React.useRef(0);
  useEffect(() => {
    const current = ++generation.current;
    setScheme("light");
    setContrast("system");
    setReady(false);
    setMessage("");
    setError("");
    setSaving(false);
    if (identity)
      request()
        .then((value) => {
          if (current !== generation.current) return;
          setScheme(value.scheme);
          setContrast(value.contrast);
          setRevision(value.revision);
          setReady(true);
        })
        .catch((e) => {
          if (current === generation.current) setError(e.message);
        });
    return () => {
      generation.current++;
    };
  }, [identity]);

  const [scheme, setScheme] = useState<Scheme>("light");
  const [contrast, setContrast] = useState<Contrast>("system");
  const systemDark = useMedia("(prefers-color-scheme: dark)");
  const systemHigh = useMedia("(prefers-contrast: more)");
  const forced = useMedia("(forced-colors: active)");
  const reducedTransparency = useMedia(
    "(prefers-reduced-transparency: reduce)",
  );
  const dark = scheme === "dark" || (scheme === "system" && systemDark);
  const high = contrast === "high" || systemHigh || forced;
  const glass = contrast === "glass" && !high && !reducedTransparency;
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("pf-v6-theme-dark", dark);
    root.classList.toggle("pf-v6-theme-high-contrast", high);
    root.classList.toggle("pf-v6-theme-glass", glass);
    root.style.colorScheme = dark ? "dark" : "light";
  }, [dark, high, glass]);
  return {
    ready: ready && !!identity,
    saving,
    message,
    error,
    save: async () => {
      if (!ready || saving) return;
      const current = generation.current;
      setSaving(true);
      setMessage("");
      setError("");
      try {
        const value = await request({ revision, scheme, contrast }, revision);
        if (current === generation.current) {
          setRevision(value.revision);
          setMessage("外観設定を保存しました。");
        }
      } catch (e) {
        if (current === generation.current) setError((e as Error).message);
      } finally {
        if (current === generation.current) setSaving(false);
      }
    },
    scheme,
    setScheme,
    contrast,
    setContrast,
    dark,
    high,
    glass,
    glassBlocked: systemHigh || forced || reducedTransparency,
    systemOverride: systemHigh || forced,
  };
}

type Appearance = ReturnType<typeof useAppearance>;
export function AppearanceMenu({ appearance: a }: { appearance: Appearance }) {
  const [open, setOpen] = useState(false);
  return (
    <Popover
      id="appearance"
      aria-label="外観設定"
      position="bottom-end"
      isVisible={open}
      shouldOpen={() => setOpen(true)}
      shouldClose={() => setOpen(false)}
      maxWidth="min(26rem, calc(100vw - 2rem))"
      distance={8}
      showClose={false}
      bodyContent={
        <div className="appearance-options" id="appearance-options">
          {a.error && <Alert variant="danger" isInline title={a.error} />}
          {a.message && <p role="status">{a.message}</p>}
          <section aria-labelledby="appearance-scheme-label">
            <h2 id="appearance-scheme-label">Color scheme</h2>
            <ToggleGroup aria-label="Color scheme">
              {(
                [
                  ["system", "System"],
                  ["light", "Light"],
                  ["dark", "Dark"],
                ] as const
              ).map(([value, label]) => (
                <ToggleGroupItem
                  key={value}
                  text={label}
                  isSelected={a.scheme === value}
                  onChange={() => a.setScheme(value)}
                />
              ))}
            </ToggleGroup>
          </section>
          <section aria-labelledby="appearance-contrast-label">
            <h2 id="appearance-contrast-label">Contrast mode</h2>
            <ToggleGroup aria-label="Contrast mode">
              {(
                [
                  ["system", "System"],
                  ["default", "Default"],
                  ["high", "High contrast"],
                  ["glass", "Glass"],
                ] as const
              ).map(([value, label]) => (
                <ToggleGroupItem
                  key={value}
                  text={label}
                  isSelected={a.contrast === value}
                  isDisabled={value === "glass" && a.glassBlocked}
                  onChange={() => a.setContrast(value)}
                />
              ))}
            </ToggleGroup>
          </section>
          {a.ready && (
            <Button isDisabled={a.saving} onClick={a.save}>
              自分の外観設定を保存
            </Button>
          )}
          <WaitingSettingsButton close={() => setOpen(false)} />
          {a.systemOverride && (
            <p role="status">OS の高コントラスト設定を優先しています。</p>
          )}
          {!a.systemOverride && a.glassBlocked && (
            <p role="status">
              OS の透明度設定により Glass を無効にしています。
            </p>
          )}
        </div>
      }
    >
      <Button
        aria-label="外観設定"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? "appearance-options" : undefined}
        variant="control"
      >
        <svg
          className="appearance-icon"
          viewBox="0 0 24 24"
          aria-hidden="true"
          focusable="false"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
        >
          {a.dark ? (
            <path d="M20 14.2A8.5 8.5 0 0 1 9.8 4a8.5 8.5 0 1 0 10.2 10.2Z" />
          ) : (
            <>
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" />
            </>
          )}
        </svg>
      </Button>
    </Popover>
  );
}
