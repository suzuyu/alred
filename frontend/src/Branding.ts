export const defaultBranding = {
  header_display_name: "alred",
  header_text_color: "auto",
  header_font_size: 26,
  favicon_preset: "a-red",
  favicon_url: "/favicon.ico",
};
export const faviconPresets = ["blue", "red"].flatMap((color) =>
  ["cube", "network", "a"].map((shape) => ({
    id: `${shape}-${color}`,
    label: `${color === "blue" ? "青" : "赤"}・${{ cube: "キューブ", network: "ネットワーク", a: "A" }[shape]}`,
  })),
);
export function applyFavicon(url: string) {
  let link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!link) {
    link = document.createElement("link");
    link.rel = "icon";
    document.head.append(link);
  }
  link.href = url;
}

// No original bytes/EXIF are sent to the server. Preserve aspect ratio and pad.
export async function faviconUpload(file: File): Promise<string> {
  if (
    !["image/png", "image/jpeg"].includes(file.type) ||
    file.size > 2 * 1024 * 1024
  ) {
    throw new Error("2 MiB 以下の PNG／JPEG を選択してください。");
  }
  const bitmap = await createImageBitmap(file);
  try {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 256;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("画像を変換できません。");
    const scale = Math.min(256 / bitmap.width, 256 / bitmap.height);
    const w = bitmap.width * scale,
      h = bitmap.height * scale;
    ctx.drawImage(bitmap, (256 - w) / 2, (256 - h) / 2, w, h);
    return canvas.toDataURL("image/png").split(",")[1];
  } finally {
    bitmap.close();
  }
}
