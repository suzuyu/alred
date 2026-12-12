export function openOverlayWork(id: string) {
  window.dispatchEvent(new CustomEvent("alred-overlay-work", { detail: id }));
}
export function overlayWorkId() {
  const id = new URL(location.href).searchParams.get("overlay_work") || "";
  return /^[a-f0-9]{32}$/.test(id) ? id : "";
}
export function workDate(value: string | number) {
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  if (Number.isNaN(date.getTime())) return "未取得";
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  })
    .format(date)
    .replace(" ", "T");
}
