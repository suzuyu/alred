export const collectedAtLabel = "取得日時（JST / UTC+9）";
export function topologyTime(value: unknown): string {
  if (typeof value !== "string" || !/(Z|[+-]\d{2}:\d{2})$/i.test(value))
    return "未取得";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "未取得";
  return new Date(date.getTime() + 9 * 3600_000).toISOString().slice(0, 19);
}
