export const animations = {
  character: {
    label: "キャラクター",
    load: () => import("./runner/animation.js"),
  },
};
export const games = {
  "packet-runner": {
    label: "Packet Runner",
    load: () => import("./runner/runtime.js"),
    versions: { 60: "v18-60-1", 180: "v18" },
    sharing: true,
  },
};
export const names = ["ハチワレ", "柴犬", "三毛猫", "白ウサギ"];
export const targets = { collection: "収集・正常性確認", ai: "AI Chat" };
export type Target = keyof typeof targets;
export type Mode = "off" | keyof typeof animations | keyof typeof games;
export type Policy = {
  revision: number;
  animations: (keyof typeof animations)[];
  games: (keyof typeof games)[];
  skins: number[];
  animate_on: Target[];
  play_on: Target[];
  initial: Mode;
  shared: boolean;
  limit: number;
};
export type Choice = {
  revision: number;
  mode: Mode;
  targets: Target[];
  skin: number;
};
export type Display = { key: string; policy: Policy; choice: Choice };
export type Request = (
  path: string,
  body?: object,
  revision?: number,
) => Promise<any>;
export type Guide = "off" | "icon" | "text";
export const standard = {
  duration: 60,
  difficulty: 1,
  ramp: 90,
  variant: 0,
  practice: 0,
};
export type Division = keyof (typeof games)["packet-runner"]["versions"];
export type Options = typeof standard & { guide: Guide };
export type Result = {
  score: number;
  won: boolean;
  seconds: number;
  skin: number;
  course: number;
  points: Record<string, number>;
  medals: string[];
};
export type Controls = {
  destroy: () => void;
  pause: (pause: boolean) => void;
  setDark: (value: boolean) => void;
  setGuide?: (value: Guide) => void;
  setPlayer?: (value: string) => void;
  focus?: () => void;
};
export const entries = <T extends object>(obj: T) =>
  Object.entries(obj) as [keyof T, T[keyof T]][];
export function modes(policy: Policy) {
  return [
    ["off", "表示しない"],
    ...policy.animations.map((id) => [id, animations[id].label]),
    ...policy.games.map((id) => [id, "キャラクター + " + games[id].label]),
  ] as [Mode, string][];
}
