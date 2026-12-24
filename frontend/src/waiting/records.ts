import { createScoreboard } from "./runner/scores";
import {
  games,
  standard,
  type Division,
  type Options,
  type Result,
} from "./registry";

export const presets = {
  duration: [
    [60, "1 分（標準・ライフ 1）"],
    [180, "3 分"],
    [240, "4 分"],
    [270, "4 分 30 秒"],
    [300, "5 分"],
  ],
  difficulty: [
    [0, "やさしい"],
    [1, "標準"],
    [2, "むずかしい"],
  ],
  ramp: [
    [60, "急速"],
    [90, "標準"],
    [120, "ゆっくり"],
  ],
  variant: [
    [0, "おまかせ"],
    [1, "A"],
    [2, "B"],
    [3, "C"],
  ],
  practice: [
    [0, "通し"],
    [1, "データセンター"],
    [2, "海底"],
    [3, "クラウド"],
    [4, "ボス戦"],
  ],
  guide: [
    ["off", "オフ"],
    ["icon", "アイコン"],
    ["text", "文字"],
  ],
} as const;
export const defaults: Options = { ...standard, guide: "off" };
export const ranked = (o: Options) => !o.practice;
export const eligible = (o: Options): o is Options & { duration: Division } =>
  (o.duration === 60 || o.duration === 180) &&
  o.difficulty === standard.difficulty &&
  o.ramp === standard.ramp &&
  o.practice === standard.practice &&
  o.variant === standard.variant;
export const versionKey = (o: Options) => {
  const rules = games["packet-runner"].versions;
  return [
    o.duration === 60 ? rules[60] : rules[180],
    o.duration,
    o.difficulty,
    o.ramp,
  ].join(".");
};
type Personal = {
  high: number;
  medals: string[];
  player: string;
  // The original field always contains a three-minute run, even for old saves.
  recent?: Result;
  recent60?: Result;
  tables: Record<string, string>;
};
const empty = (): Personal => ({ high: 0, medals: [], player: "", tables: {} });

// One store per signed-in account. No session, job or device identifiers.
export class Records {
  readonly key: string;
  options = { ...defaults };
  info = empty();
  persistent = false;
  failed = false;
  constructor(owner: string) {
    this.key = "alred.waiting." + owner;
    try {
      const raw = localStorage.getItem(this.key);
      if (!raw) return;
      if (raw.length > 1024 * 1024) {
        this.failed = true;
        return;
      }
      const value = JSON.parse(raw);
      for (const k of Object.keys(presets) as (keyof Options)[]) {
        if (presets[k].some(([id]) => id === value.options?.[k]))
          Object.assign(this.options, { [k]: value.options[k] });
      }
      const r = value.info;
      if (
        !Number.isSafeInteger(r.high) ||
        r.high < 0 ||
        r.high > 100000 ||
        typeof r.player !== "string" ||
        !Array.isArray(r.medals) ||
        !r.medals.every((m: unknown) => typeof m === "string") ||
        !r.tables ||
        typeof r.tables !== "object" ||
        Array.isArray(r.tables) ||
        !Object.values(r.tables).every((v) => typeof v === "string")
      ) {
        this.failed = true;
        return;
      }
      this.info = {
        high: r.high,
        player: r.player.slice(0, 24),
        medals: r.medals,
        tables: r.tables,
        recent60: Number.isSafeInteger(r.recent60?.score)
          ? r.recent60
          : undefined,
        recent: Number.isSafeInteger(r.recent?.score) ? r.recent : undefined,
      };
      this.persistent = true;
    } catch {
      this.failed = true;
    }
  }
  save() {
    if (!this.persistent) return;
    try {
      localStorage.setItem(
        this.key,
        JSON.stringify({ options: this.options, info: this.info }),
      );
      this.failed = false;
    } catch {
      this.failed = true;
    }
  }
  configure(options: Options, persist: boolean) {
    this.options = options;
    if (!persist && !this.persistent) this.failed = false;
    if (this.persistent && !persist) {
      try {
        localStorage.removeItem(this.key);
        this.failed = false;
      } catch {
        this.failed = true;
        return;
      }
    }
    this.persistent = persist;
    this.save();
  }
  clear() {
    this.info = empty();
    this.save();
  }
  board(o: Options) {
    if (!ranked(o)) return createScoreboard(null);
    return createScoreboard(versionKey(o), {
      getItem: (key) => this.info.tables[key] ?? null,
      setItem: (key, v) => {
        this.info.tables[key] = v;
        this.save();
      },
    });
  }
  recent(duration: Division) {
    return duration === 60 ? this.info.recent60 : this.info.recent;
  }
  finish(o: Options, r: Result) {
    if (!ranked(o)) return;
    this.info.high = Math.max(this.info.high, r.score);
    this.info.medals = [...new Set([...this.info.medals, ...r.medals])];
    if (eligible(o)) this.info[o.duration === 60 ? "recent60" : "recent"] = r;
    this.save();
  }
}
