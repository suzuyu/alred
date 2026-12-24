import React, { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import type { Additional } from "./CheckExceptionPreview";

type Device = { id: string; host: string; fabric: string; infra: string };
type Source = {
  ident: string;
  created: string;
  fabric: string;
  ids: string[];
  profiles: string[];
};
type Selection = { fabric: string; ids: string[]; path: string };
type Props = {
  project: string;
  post: (path: string, body: object) => Promise<any>;
  profile?: string;
  original: Selection[];
  apply: (sources: Additional[]) => void;
  cancel: () => void;
};
const key = (fabric: string, id: string) => JSON.stringify([fabric, id]);
const identity = (d: Device) => key(d.fabric, d.id);
const job = (s: Selection) => decodeURIComponent(s.path.split("/").at(-5)!);
const keys = (items: Selection[]) =>
  new Set(items.flatMap((t) => t.ids.map((id) => key(t.fabric, id))));

export function ExceptionTargets({
  project,
  post,
  original,
  profile = "",
  apply,
  cancel,
}: Props) {
  const root = "projects/" + encodeURIComponent(project);
  const endpoint = root + "/check-exceptions/";
  const [devices, setDevices] = useState<Device[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [inventory, setInventory] = useState("");
  const [ids, setIds] = useState(() => keys(original));
  const [manual, setManual] = useState<Record<string, string>>({});
  const [infra, setInfra] = useState(""),
    [fabric, setFabric] = useState("");
  const [query, setQuery] = useState(""),
    [page, setPage] = useState(0);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(true);
  const [selectedProfile, setSelectedProfile] = useState(profile);
  const [before, setBefore] = useState<number | null>(null);
  async function older() {
    setBusy(true);
    setError("");
    try {
      const r = await post(endpoint + "targets", {
        profile,
        before,
        inventory,
      });
      setSources((prev) => [...prev, ...r.sources]);
      setBefore(r.before);
      if (!selectedProfile && r.sources.length)
        setSelectedProfile(r.sources[0].profiles[0]);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    let active = true;
    async function load() {
      const all: Source[] = [];
      let before = null,
        generation = null,
        rows: Device[] = [];
      do {
        const r = await post(endpoint + "targets", {
          profile,
          before,
          inventory: generation,
        });
        if (!active) return;
        if (!before) rows = r.devices;
        generation = r.inventory;
        all.push(...r.sources);
        before = r.before;
      } while (
        before &&
        (!all.length ||
          original.some(
            (t) =>
              !all.some((s) => s.ident === job(t) && s.fabric === t.fabric),
          ))
      );
      setBefore(before);
      setDevices(rows);
      setSources(all);
      setInventory(generation!);
      if (!profile && all.length) setSelectedProfile(all[0].profiles[0]);
    }
    load()
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
      mounted.current = false;
    };
  }, [project, profile]);
  const selected = devices.filter((d) => ids.has(identity(d)));
  const previous = keys(original);
  const removed = [...previous].filter((k) => !ids.has(k));
  const added = selected.filter((d) => !previous.has(identity(d)));
  const visible = devices.filter(
    (d) =>
      (!infra || infra === d.infra) &&
      (!fabric || fabric === d.fabric) &&
      [d.host, d.id].some((t) =>
        t.toLowerCase().includes(query.trim().toLowerCase()),
      ),
  );
  const fabrics = [
    ...new Set(
      devices.filter((d) => !infra || d.infra === infra).map((d) => d.fabric),
    ),
  ];
  const matches = useMemo(
    () =>
      sources
        .filter((s) => s.profiles.includes(selectedProfile))
        .map((s) => ({ ...s, known: new Set(s.ids) })),
    [sources, selectedProfile],
  );
  const groups = [...new Set(selected.map((d) => d.fabric))].map((f) => {
    const rows = selected.filter((d) => d.fabric === f);
    const prior = original.find((t) => t.fabric === f);
    const options = matches
      .filter((s) => s.fabric === f)
      .map((s) => ({ ...s, missing: rows.filter((d) => !s.known.has(d.id)) }));
    const chosen = options.find((s) => s.ident === manual[f]);
    const automatic =
      options.find(
        (s) => prior && job(prior) === s.ident && !s.missing.length,
      ) ??
      options.find((s) => !s.missing.length) ??
      options.slice().sort((a, b) => a.missing.length - b.missing.length)[0];
    const choice = manual[f] ? chosen : automatic;
    return {
      f,
      rows,
      options,
      automatic,
      chosen: choice,
      missing: choice?.missing ?? rows,
    };
  });
  function add(rows: Device[]) {
    setIds(new Set([...ids, ...rows.map(identity)]));
  }
  async function resolve() {
    setBusy(true);
    setError("");
    try {
      const targets: Additional[] = [];
      for (const { f, rows, chosen } of groups) {
        if (!chosen) throw Error("資料を選択してください。");
        const { ident, created } = chosen;
        const file = await post(endpoint + "source", {
          inventory,
          ident,
          fabric: f,
          profile: selectedProfile,
        });
        if (!mounted.current) return;
        const path =
          root +
          "/saved-results/" +
          encodeURIComponent(ident) +
          "/artifacts/" +
          encodeURIComponent(file.artifact) +
          "/check-exceptions/preview";
        const data = await post(path, {
          scope_id: project,
          generation: file.generation,
        });
        if (!mounted.current) return;
        const names = new Map(data.devices.map((d: Device) => [d.id, d.host]));
        if (
          data.fabric !== f ||
          data.inventory !== inventory ||
          file.generation !== data.generation ||
          rows.some((d) => names.get(d.id) !== d.host)
        )
          throw Error(
            "資料と現在の台帳が一致しません。対象と資料を選び直してください。",
          );
        targets.push({
          profile: selectedProfile,
          path,
          created,
          fabric: f,
          ids: rows.map((d) => d.id),
          data,
          generation: file.generation,
        });
      }
      apply(targets);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="exception-target project-targets"
      aria-label="Project の対象機器"
    >
      <Title headingLevel="h4">Project 内から選択</Title>
      <p>
        閲覧できる公開機器を表示します。全台は現在の公開 ID
        で固定し、今後追加される機器は含めません。複数の Fabric
        に所属する機器は所属ごとに選択します。
      </p>
      {error && <Alert isInline variant="warning" title={error} />}
      {busy && <p role="status">台帳と資料を確認しています…</p>}
      {!busy &&
        !error &&
        !!inventory &&
        (devices.length === 0 ? (
          <p>
            選べる機器がありません。公開台帳と資料の閲覧権限を確認してください。
          </p>
        ) : (
          sources.length === 0 && (
            <p>
              照合できる通常点検がありません。台帳の公開後に対象の Profile
              で収集した結果を確認してください。
            </p>
          )
        ))}
      <fieldset disabled={busy}>
        {before && (
          <Button type="button" variant="link" onClick={() => void older()}>
            過去の資料をさらに読み込む
          </Button>
        )}
        <div className="exception-grid">
          <label>
            基盤
            <select
              value={infra}
              onChange={(e) => {
                setInfra(e.target.value);
                setFabric("");
                setPage(0);
              }}
            >
              <option value="">すべて</option>
              {[...new Set(devices.map((d) => d.infra))].map((i) => (
                <option key={i}>{i}</option>
              ))}
            </select>
          </label>
          <label>
            Fabric
            <select
              aria-label="Fabric"
              value={fabric}
              onChange={(e) => {
                setFabric(e.target.value);
                setPage(0);
              }}
            >
              <option value="">すべて</option>
              {fabrics.map((f) => (
                <option key={f}>{f}</option>
              ))}
            </select>
          </label>
          <label>
            機器名・公開 ID
            <input
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPage(0);
              }}
            />
          </label>
        </div>
        <div className="exception-actions">
          <Button
            type="button"
            variant="secondary"
            onClick={() => add(devices)}
          >
            Project 全台を選択（{devices.length}）
          </Button>
          <Button
            type="button"
            variant="secondary"
            isDisabled={!fabric}
            onClick={() => add(devices.filter((d) => d.fabric === fabric))}
          >
            指定 Fabric 全台を追加
          </Button>
          <Button
            type="button"
            variant="secondary"
            onClick={() => add(visible)}
          >
            検索一致を全件追加（{visible.length}）
          </Button>
          <Button
            type="button"
            variant="link"
            onClick={() => setIds(new Set())}
          >
            全解除
          </Button>
        </div>
        <strong>
          選択 {ids.size} 件（絞り込み外{" "}
          {ids.size - visible.filter((d) => ids.has(identity(d))).length} 件）
          ／ 追加 {added.length}・解除 {removed.length}
        </strong>
        <details>
          <summary>選択内容と変更差分</summary>
          {selected.map((d) => (
            <div key={identity(d)}>
              {previous.has(identity(d)) ? "継続" : "追加"}　{d.fabric} ／{" "}
              {d.host}（{d.id}）
            </div>
          ))}
          {removed.map((k) => (
            <div key={k}>解除　{JSON.parse(k).join(" ／ ")}</div>
          ))}
        </details>
        <div className="exception-grid">
          {visible.slice(page * 10, page * 10 + 10).map((d) => (
            <label key={identity(d)}>
              <input
                type="checkbox"
                checked={ids.has(identity(d))}
                onChange={(e) => {
                  const next = new Set(ids);
                  if (e.target.checked) next.add(identity(d));
                  else next.delete(identity(d));
                  setIds(next);
                }}
              />{" "}
              {d.host} ／ {d.fabric}（{d.id}）
            </label>
          ))}
        </div>
        {visible.length > 10 && (
          <div>
            <Button
              type="button"
              variant="link"
              isDisabled={!page}
              onClick={() => setPage(page - 1)}
            >
              前の 10 件
            </Button>
            {page + 1} / {Math.ceil(visible.length / 10)}
            <Button
              type="button"
              variant="link"
              isDisabled={page * 10 + 10 >= visible.length}
              onClick={() => setPage(page + 1)}
            >
              次の 10 件
            </Button>
          </div>
        )}
        {!profile && (
          <label>
            試算対象の Profile
            <select
              value={selectedProfile}
              onChange={(e) => {
                setSelectedProfile(e.target.value);
                setManual({});
              }}
            >
              {[...new Set(sources.flatMap((s) => s.profiles))].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
        )}
        {groups.map(({ f, rows, options, automatic, chosen, missing }) => (
          <div key={f}>
            <label>
              Fabric {f}（{rows.length} 台）の通常点検
              <select
                value={manual[f] ?? ""}
                onChange={(e) => setManual({ ...manual, [f]: e.target.value })}
              >
                <option value="">
                  自動選択
                  {automatic
                    ? " ／ " + new Date(automatic.created).toLocaleString()
                    : " ／ 資料なし"}
                </option>
                {options.map((s) => (
                  <option key={s.ident} value={s.ident}>
                    {new Date(s.created).toLocaleString()} ／ 不足{" "}
                    {s.missing.length} 台 ／ {s.ident.slice(0, 8)}
                  </option>
                ))}
              </select>
            </label>
            {chosen && (
              <details>
                <summary>選択した資料の詳細</summary>
                <p>
                  収集日時　{new Date(chosen.created).toLocaleString()}（
                  {Intl.DateTimeFormat().resolvedOptions().timeZone}）
                </p>
                <p>
                  実行 ID　<code>{chosen.ident}</code>
                </p>
              </details>
            )}
            {!!missing.length && (
              <p role="alert">
                未照合 {missing.length} 台（
                {missing.map((d) => d.host).join("、")}）。同じ
                Profile・台帳版で全対象を収集した資料を選ぶか、対象を見直してください。
              </p>
            )}
          </div>
        ))}
        {!!inventory && selected.length !== ids.size && (
          <p role="alert">
            現在の台帳で確認できない選択があります。全解除して選び直してください。
          </p>
        )}
        <Button
          type="button"
          isDisabled={
            !ids.size ||
            selected.length !== ids.size ||
            groups.some((g) => g.missing.length > 0)
          }
          onClick={() => void resolve()}
        >
          対象と資料を確定
        </Button>
      </fieldset>
      <Button type="button" variant="link" isDisabled={busy} onClick={cancel}>
        選択を取り消す
      </Button>
    </section>
  );
}
